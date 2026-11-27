"""One document parse in a child process (python -m synapse.knowledge.docjob SRC ROOT AUDIENCE APPROVER DATE TAGS).

The parent kills it on a timeout; the limits below stop a parser bomb from taking the service's memory or CPU.
Exit 0: written. Exit 2: refused, the reason on stdout. Any other exit: a crash, the parent reports a fixed reason."""
import sys
from pathlib import Path

from synapse.knowledge.docparse import IngestRefused, ingest


class _NoChain:
    def write(self, event) -> None:   # the console writes the audit row for this action; the child has no chain
        pass


def main(argv: list[str]) -> int:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
        resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    except (ImportError, ValueError, OSError):   # shortcut: macOS refuses RLIMIT_AS; the parent's timeout still bounds the run
        pass
    src, root, audience, approver, date, tags = argv
    try:
        ingest(Path(src), Path(root), audience=audience, approved_by=approver, effective_date=date, tags=tags, chain=_NoChain())
    except IngestRefused as e:
        print(e.reason)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
