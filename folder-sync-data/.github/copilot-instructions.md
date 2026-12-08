# Workspace instructions

- Python project using the standard library and Tkinter.
- Keep the GUI, synchronization engine, configuration, Windows service entry point, tests, and documentation separate.
- Preserve source files and mirror create, update, and delete operations to the target.
- For remote UNC paths, users may enter `\\server\share\folder` and set a port if their environment requires one; SMB is normally reached through the UNC path and port is informational unless custom transport is implemented.
- Use atomic replacement for file copies and retry briefly for locked files.
- Never delete source files.
- Run unit tests after code changes.
