"""One entry for every seed: `scripts/seed <construct> [--dry-run] [--check] [--force] [--pack P]` (python -m synapse.seeding).

A construct is a plan (one Item per object and the action it would take) and an apply for one Item. The runner prints
one line per object, then applies, previews or checks. Exit codes: 0 done or nothing to do, 1 a step failed (rerun is
safe), 2 usage error or a prerequisite is missing, 3 --dry-run would change something or --check found drift."""
