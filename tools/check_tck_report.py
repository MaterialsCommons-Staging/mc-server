"""Reject failed, empty, or incomplete Eclipse TCK console reports."""

import re
import sys
from pathlib import Path


def check_report(report: str) -> bool:
    """Return whether Eclipse reported a completed, nonempty successful run."""
    report = re.sub(r"\x1b\[[0-9;]*m", "", report)
    passed = re.findall(r"Passed tests:\s*(\d+)", report)
    failed = re.findall(r"Failed tests:\s*(\d+)", report)
    return (
        len(passed) == len(failed) == 1
        and int(passed[0]) > 0
        and int(failed[0]) == 0
        and "All tests passed" in report
        and "Test run complete" in report
        and "Failures:" not in report
    )


if __name__ == "__main__":
    if not check_report(Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")):
        sys.exit("TCK did not report a completed, nonempty run with no failures; see validator.log.")
