import getpass
from go_review import run, credential

if __name__ == "__main__":
    answer, _ = run(
        "Without tools, evaluate Python sum(range(5)). Reply exactly RUNLOOM_ followed by the integer.",
        credential() or getpass.getpass("Go API key (hidden): ").strip(),
    )
    if answer != "RUNLOOM_10":
        raise SystemExit("Unexpected answer")
    print("PASS", answer)
