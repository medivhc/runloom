"""Set inherited resource limits, then replace this process with the adapter.

Started only by adapter_io after command_policy checks the original command.
Keeping the limits out of preexec_fn avoids threaded-fork hazards.
"""

import json
import os
import resource
import sys


def main():
    if len(sys.argv) < 3:
        print("命令包装参数无效", file=sys.stderr)
        raise SystemExit(126)
    try:
        limits = json.loads(sys.argv[1])
    except (ValueError, TypeError):
        print("命令资源限制格式无效", file=sys.stderr)
        raise SystemExit(126)
    if not isinstance(limits, dict):
        print("命令资源限制格式无效", file=sys.stderr)
        raise SystemExit(126)
    args = sys.argv[2:]
    mapping = {
        "cpu_seconds": (resource.RLIMIT_CPU, 1),
        "memory_mb": (resource.RLIMIT_AS, 1024 * 1024),
        "file_size_mb": (resource.RLIMIT_FSIZE, 1024 * 1024),
        "open_files": (resource.RLIMIT_NOFILE, 1),
        "processes": (resource.RLIMIT_NPROC, 1),
    }
    try:
        for name, value in limits.items():
            if name == "core":
                if value:
                    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
                continue
            if name not in mapping or type(value) is not int or value <= 0:
                raise ValueError(name)
            resource_id, scale = mapping[name]
            soft, hard = resource.getrlimit(resource_id)
            wanted = value * scale
            # Hard limits cannot be raised without extra privilege. Keep an
            # already stricter host limit instead of failing the launch.
            if hard != resource.RLIM_INFINITY:
                wanted = min(wanted, hard)
            resource.setrlimit(resource_id, (wanted, hard))
    except (ValueError, resource.error, OSError):
        print("命令资源限制设置失败", file=sys.stderr)
        raise SystemExit(126)
    try:
        os.execvp(args[0], args)
    except OSError:
        print("执行机命令启动失败", file=sys.stderr)
        raise SystemExit(127)


if __name__ == "__main__":
    main()
