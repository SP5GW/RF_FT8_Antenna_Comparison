# Coding Standards

## 1. Language

- Implement the application in Python 3.10 or later.
- Application shall be running under Windows operating system.
- Follow PEP 8 conventions for formatting and naming.
- Use English for code, comments, documentation and log messages.

## 2. Simplicity and maintainability

- Write straightforward code that a junior Python developer can understand, maintain and extend.
- Follow the KISS principle (Keep It Simple, Stupid): use the simplest solution that meets the functional requirements. Avoid unnecessary abstractions, design patterns, dependencies and overengineering. Simplicity must not compromise reliability or code quality.
- Use descriptive names for variables, functions and modules.
- Keep functions short and focused on a single responsibility.
- Separate configuration, hardware control, scheduling and logging logically. Create separate modules only when they improve readability.
- Store configurable parameters in `config.yaml`; do not hardcode deployment-specific values.
- Prefer the Python standard library. Use external packages only when justified.
- Use simple type hints where they improve clarity.

## 3. Documentation

- Document the purpose of each module and the public functions with concise docstrings.
- Explain non-obvious decisions, assumptions, timing constraints and hardware interactions.
- Do not comment on code that is already self-explanatory.
- Keep `README.md` up to date with installation, configuration and execution instructions.

## 4. Logging and traces

- Use Python's standard `logging` module rather than `print()` for application traces.
- Include UTC timestamps, log level and a meaningful message in each log entry.
- Support a configurable log level, defaulting to `INFO`.

| Level | Purpose |
|---|---|
| `DEBUG` | Detailed diagnostic information, including hardware commands and timing. |
| `INFO` | Application start/stop, measurement session start/stop and antenna selection. |
| `WARNING` | Recoverable issues, missed switching deadlines or unexpected conditions. |
| `ERROR` | Failed operations, serial communication errors or invalid configuration. |
| `CRITICAL` | Unrecoverable errors requiring immediate application termination. |

- Write application traces to the console and a log file (e.g. `application.log`).
- Include exception details where useful for troubleshooting.
- Keep application traces separate from measurement data in `ANT_SW.TXT`.
- Avoid excessive logging during normal operation.

Example:

```text
2026-12-24T21:00:00.000Z INFO Measurement session started
2026-12-24T21:00:29.135Z INFO Selected ANT2 (relay 4)
2026-12-24T21:00:59.000Z ERROR Relay communication failed
```

## 5. Error handling and testing

- Validate configuration before starting the application.
- Handle expected exceptions explicitly; never silently ignore errors.
- Release resources and terminate safely when a critical operation fails.
- Write focused tests for essential logic, particularly configuration parsing, scheduling and antenna mapping.
- Keep tests independent of physical hardware where practical.

**Guiding principle:** Prefer simple, readable and reliable code over sophisticated solutions that are difficult to maintain.
