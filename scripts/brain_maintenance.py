"""Account-local entry points for schedulers. No credentials or memory in a job."""
import argparse
import json
import time
from pathlib import Path

import profile_dreaming as dream


def snapshot(base, now=None):
    """Aggregates only. Neither a check nor a new installation enrolls a user."""
    if not dream.enabled(base):
        return {"enabled": False}
    return dream.weekly_summary(base, now or int(time.time() * 1000))


def run(action, base):
    from codex_dialogue import safe_file
    import open_profile
    if action in ("review", "status"):
        return snapshot(base)
    if action == "tick-profile":
        # Keep the pre-existing local report current. An absent grant on an
        # independent installation is never permission to scan scratch chats.
        import user_profile
        if dream.enabled(base):
            user_profile.refresh(base)
        open_profile.tick(base)
        return snapshot(base)
    if not dream.enabled(base):
        return {"enabled": False}
    if action in ("dream", "recover"):
        # Re-use the same lock, pending source batch and durable deadlines.
        prior = open_profile.status(base)
        if prior.get("retry_at", 0) > int(time.time() * 1000):
            return {**snapshot(base), "pending_deadline": True}
        open_profile.tick(base)
    elif action == "learn":
        import semantic_worker
        semantic_worker.tick(base)
    elif action == "consolidate":
        import experience_exchange
        experience_exchange.service(base, "refine")
    elif action == "sync":
        binding = base / "sync-identity.json"
        if not safe_file(binding) or not binding.is_file():
            return {"enabled": True, "sync": "unbound"}
        import experience_exchange
        import portable_observations
        experience_exchange.service(base, "sync")
        if dream.enabled(base):
            portable_observations.cycle(base)
    else:
        raise ValueError("unknown maintenance action")
    return snapshot(base)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("learn", "dream", "consolidate", "review",
                                            "recover", "status", "sync", "tick-profile"))
    args = parser.parse_args()
    print(json.dumps(run(args.action, Path.home().resolve() / ".codex/engineering-experience")))
