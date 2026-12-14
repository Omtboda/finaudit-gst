# Local configuration overrides

Packaged defaults live in `src/audit_engine/config/defaults/`. Put a file with the
same name here (for example `audit_rules.yaml`) containing only the keys you want to
change; it is deep-merged over the defaults and validated on load.
Point the engine at another folder with `AUDIT_ENGINE_CONFIG_DIR`.
