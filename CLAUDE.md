# Working on NZX OS

- The FastAPI application lives in `backend/app/`. The frontend is plain HTML,
  CSS and JavaScript in `frontend/`. Dependencies are in
  `backend/requirements.txt`; see the README for local startup.
- Use disposable data and tmux sessions for checks. Session commands run with
  the panel service user's privileges. Ask before running live commands or
  restarting deployed services.
- Preserve API compatibility, authorization checks, and existing SQLite data
  when changing routes or schema.
- Keep credentials, live state, and private deployment details out of commits.
  Validate any Windows agent template before distributing it.
- For changes, run the relevant checks and report which behavior was verified.
