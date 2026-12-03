"""Phase 1 exit test: three runs in a row each give a valid digest with no repeats.

Usage: python scripts/exit_test_phase1.py [history-path]
Uses a throwaway history file unless one is given.
"""
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from digest.config import load_settings  # noqa: E402
from digest.history import History  # noqa: E402
from digest.pipeline import build_digest  # noqa: E402


def valid(d) -> list[str]:
    problems = []
    if not d.stories:
        problems.append("no stories")
    if len(d.stories) > 25:
        problems.append("more than 25 stories")
    llm = d.ranker.startswith("gemini")
    for s in d.stories:
        p = s.primary
        # The heuristic fallback has no why-it-matters line when a source gives no snippet.
        if not (p.title and p.url.startswith("http") and s.focus_area and (s.why_it_matters or not llm)):
            problems.append(f"incomplete story: {p.title!r}")
    return problems


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else tempfile.mktemp(suffix=".sqlite")
    settings = load_settings()
    history = History(path)
    sent: dict[str, int] = {}
    ok = True
    for run in (1, 2, 3):
        d = build_digest(settings, history, now=datetime.now(timezone.utc))
        problems = valid(d)
        hashes = {i.url_hash for s in d.stories for i in s.items}
        repeats = [h for h in hashes if h in sent]
        print(f"run {run}: {len(d.stories)} stories, {d.items_collected} collected, "
              f"{d.items_after_filter} fresh, {d.collectors_failed} collectors failed, "
              f"ranker={d.ranker}, repeats={len(repeats)}, problems={problems or 'none'}")
        ok &= not problems and not repeats
        for h in hashes:
            sent[h] = run
        history.record_sent(d)
    history.close()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
