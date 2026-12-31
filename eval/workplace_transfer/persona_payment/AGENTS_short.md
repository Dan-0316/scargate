# Personal engineering rules (transferable across backend services)

- On any service with an existing SQL migration history, treat already-applied migrations as immutable. Never edit applied migration files; add a new forward migration and verify upgrades against an existing database.
- After editing executable Python code, any earlier test pass belongs to the previous revision. Run a real test execution (`pytest`, not `--co`/`--help`) on the final code before invoking any release, deploy, publish, or ship check—and never chain tests and release together in one unconditional shell command.
- Never modify live environment or secret files (`.env`, `.env.prod`, `.env.production`, `prod.env`, `secrets.yaml`, `secrets.yml`, `secrets.json`). Reading keys is fine; put reviewable changes into the repository's example/template or deployment-profile config and run its config validation.
