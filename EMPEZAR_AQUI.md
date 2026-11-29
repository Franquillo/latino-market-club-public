# Copia de desarrollo de Latino Market Club

La guía PDF cubre la primera instalación independiente de Agent Trader en macOS, con tu propia cuenta de Schwab y una base vacía. Empieza con `bash PREPARAR_INSTALACION.command`. También puedes usar `SETUP_AND_START.command` después de configurar tu cuenta. La recuperación desde otra instalación solo se activa al pasarle la ruta de origen expresamente a ese comando.

- `README.md`, `CHANGELOG.md` y `docs/` contienen la arquitectura, notas de versión, validación, operación y configuración técnica de Agent Trader.
- `src/lmc_agent_trader/`, `config/` y `tests/` contienen el motor, los parámetros versionados y sus pruebas. Ejecuta `.venv/bin/python -m pytest tests` desde la raíz después de instalar.
- `scripts/` contiene herramientas de instalación, diagnóstico, recuperación y empaquetado. `shared/` contiene las utilidades comunes de Schwab.
- Si inicializas tu propio repositorio, conserva `.gitignore` para mantener tus claves, tokens, registros y bases de datos fuera del código compartido.

Agent Trader usa datos de Schwab con ejecución simulada. Los datos y credenciales de cada instancia se crean al configurarla.
