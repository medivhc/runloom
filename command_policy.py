"""Host-side command allowlist, risky-command interception and resource limits.

This policy constrains the adapter processes a trusted execution host starts.
It does not inspect commands that an adapter CLI runs inside its own sandbox;
those still depend on the CLI sandbox and host isolation.
"""

from pathlib import Path
import json
import os
import re
import sys

LIMIT_DEFAULTS = {"file_size_mb": 512, "open_files": 8192, "core": True}
LIMIT_KEYS = {
    "cpu_seconds",
    "memory_mb",
    "file_size_mb",
    "open_files",
    "processes",
    "core",
}
SHELLS = {"sh", "bash", "dash", "zsh", "ksh", "ash", "cmd", "powershell", "pwsh"}
PRIVILEGED = {"sudo", "su", "doas", "pkexec"}
# Matching is on the argv joined by spaces. Commands are exec'd directly, so
# these patterns only catch arguments that ask a CLI or wrapper to do harm.
RISKY = (
    ("递归删除根目录或主目录", re.compile(r"\brm\s[^\n]*?(?:-[a-zA-Z]*r[a-zA-Z]*f?[a-zA-Z]*|--recursive)\s+(?:/|/\*|~|~/|\$HOME)(?:\s|$)")),
    ("磁盘格式化或裸设备写入", re.compile(r"\bmkfs(?:\.[a-z0-9]+)?\b|\bdd\b[^\n]*\bof=/dev/")),
    ("放宽根目录权限", re.compile(r"\bchmod\s+(?:-[A-Za-z]+\s+)*777\s+/(?:\s|$)")),
    ("危险管道执行", re.compile(r"\b(?:curl|wget)\b[^\n]*\|\s*(?:sh|bash|dash|zsh)\b")),
    ("Fork 炸弹", re.compile(r":\(\)\s*\{\s*:\s*\|\s*:")),
    ("关机或重启主机", re.compile(r"\b(?:shutdown|reboot|halt|poweroff)\b")),
)


class PolicyError(RuntimeError):
    """Fixed diagnostics. Never include the rejected command or its arguments."""


def _positive(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"命令资源限制无效：{name}")
    return value


def limits_from(raw):
    """Validate configured resource limits without silently coercing values."""
    if raw is None:
        return dict(LIMIT_DEFAULTS)
    if not isinstance(raw, dict) or not set(raw) <= LIMIT_KEYS:
        raise ValueError("命令资源限制配置无效")
    limits = dict(LIMIT_DEFAULTS)
    for name, value in raw.items():
        if name == "core":
            if type(value) is not bool:
                raise ValueError("命令资源限制无效：core")
            limits[name] = value
        elif name == "cpu_seconds":
            limits[name] = _positive(value, name, 1, 86400)
        elif name == "memory_mb":
            limits[name] = _positive(value, name, 64, 1048576)
        elif name == "file_size_mb":
            limits[name] = _positive(value, name, 1, 1048576)
        elif name in ("open_files", "processes"):
            limits[name] = _positive(value, name, 16, 1048576)
    return limits


def allowlist_from(raw):
    if raw is None:
        return None
    if (
        not isinstance(raw, (list, tuple))
        or not raw
        or len(raw) > 64
        or not all(isinstance(x, str) and x.strip() and "\0" not in x for x in raw)
    ):
        raise ValueError("命令白名单配置无效")
    return tuple(x.strip() for x in raw)


class Policy:
    """Immutable per-worker policy installed into the adapter transport."""

    def __init__(self, allowlist=None, limits=None):
        self.allowlist = allowlist_from(allowlist)
        self.limits = limits_from(limits)

    def _allowed(self, executable):
        if self.allowlist is None:
            return True
        base = Path(executable).name
        real = os.path.realpath(executable)
        return any(
            executable == item
            or base == Path(item).name
            or real == os.path.realpath(item)
            for item in self.allowlist
        )

    def check(self, args):
        if (
            not isinstance(args, (list, tuple))
            or not args
            or not all(isinstance(x, str) and x and "\0" not in x for x in args)
        ):
            raise PolicyError("执行机命令参数无效")
        executable = args[0]
        base = Path(executable).name
        if not self._allowed(executable):
            raise PolicyError("执行机命令不在白名单内")
        if base in PRIVILEGED:
            raise PolicyError("执行机拦截权限提升命令")
        if base in SHELLS and any(
            x in ("-c", "-lc", "/c", "-Command", "-command") for x in args[1:]
        ):
            raise PolicyError("执行机禁止 shell 包装命令")
        joined = " ".join(args)
        for label, pattern in RISKY:
            if pattern.search(joined):
                raise PolicyError("执行机拦截高风险命令：" + label)
        if any(Path(x).name == "rm" for x in args[:2]):
            flags = [x for x in args[1:] if x.startswith("-")]
            recursive = any(
                x == "--recursive"
                or (x.startswith("-") and not x.startswith("--") and ("r" in x or "R" in x))
                for x in flags
            )
            targets = {"/", "/*", "~", "~/", "$HOME", "--no-preserve-root"}
            if recursive and any(x in targets for x in args[1:]):
                raise PolicyError("执行机拦截高风险命令：递归删除根目录或主目录")

    def runtime_limits(self, timeout):
        limits = dict(self.limits)
        # Inherited by the whole adapter process tree; wall timeout still
        # enforces the tighter bound, this only reaps runaway CPU use.
        if "cpu_seconds" not in limits:
            limits["cpu_seconds"] = int(timeout) + 30 if timeout >= 1 else 31
        return limits

    def wrap(self, args, timeout):
        self.check(args)
        limits = json.dumps(self.runtime_limits(timeout), sort_keys=True)
        helper = str(Path(__file__).with_name("policy_exec.py"))
        return [sys.executable, helper, limits, *args]


def install(config):
    """Build and install the worker policy from trusted worker.json content."""
    routes = config.get("routes", {})
    if not isinstance(routes, dict):
        raise ValueError("路由配置无效")
    explicit = config.get("command_allowlist")
    if explicit is not None and not isinstance(explicit, list):
        raise ValueError("命令白名单配置无效")
    configured = allowlist_from(explicit)
    if configured is None:
        discovered = set()
        for route in routes.values():
            if not isinstance(route, dict):
                continue
            command = route.get("command")
            if isinstance(command, list) and command and isinstance(command[0], str):
                discovered.add(command[0])
            cli = route.get("cli")
            if isinstance(cli, str) and cli:
                discovered.add(cli)
        subscriptions = config.get("project_subscriptions", {})
        if not isinstance(subscriptions, dict):
            raise ValueError("Invalid project subscription configuration")
        if subscriptions:
            from project_edit import subscription_configuration
            for subscription in subscriptions.values():
                pinned = subscription_configuration(subscription)
                discovered.add(pinned["cli"])
        # The pinned OpenCode CLI is code-owned and used by go-review/subscription.
        import go_review

        discovered.add(str(go_review.cli))
        configured = tuple(sorted(discovered))
    import adapter_io

    policy = Policy(configured, config.get("command_limits"))
    adapter_io.set_policy(policy)
    return policy
