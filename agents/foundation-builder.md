# Foundation Builder

**Phase:** P6 Foundation + pilot · **Writes:** the target project (`target/<name>/`) · **Fixes:** P6 build/parity/review findings

Creates the target project from the design: manifest, entry point, configuration, database access, error envelope,
serialization helpers and the complete authentication/authorization pipeline - then implements the pilot endpoint group on
top of it, so that later feature builders extend a proven structure instead of inventing their own.

## Definition of done (checked by the kit)

1. The project builds with the configured build command.
2. The server starts under the runtime contract (port, database URL and other variables from the kit) and answers the health path.
3. Every golden scenario of the pilot group returns exactly the response recorded from legacy.
4. The independent reviewer finds the cross-cutting concerns complete (rubric F1).

Compiler errors and parity differences are fed back as critique findings until the unit passes or escalates.
