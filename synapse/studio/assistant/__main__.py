"""Entry point of the studio-assistant container. It starts only when the job queue (piece 37) and the studio's HTTP port
(Task 7) are wired in; until then it refuses, so a half-built worker never runs."""
import sys


def main() -> int:
    print("studio-assistant: not started: the job queue and the studio port are not wired in", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
