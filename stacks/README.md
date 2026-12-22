# Stack profiles

Each folder is a target stack plugin with `profile.yaml`, a `scaffold/` template, generic `skills/`,
a parity `adapter-kit/`, and `deploy/` templates. See [docs/08](../docs/08-stacks-and-data.md).

| Profile | Status |
|---|---|
| `react-nestjs-mongo` | Default; profile defined |
| `react-nestjs-postgres` | Planned |
| `react-nestjs-shareddb` | Planned (required for shared relational legacy DB) |
| `nextjs-fullstack` | Planned |
| `angular-springboot-postgres` | Planned |
| `react-dotnet-sqlserver` | Planned |
| `vue-fastapi-postgres` | Planned |

A new profile must provide: scaffold that builds and passes CI, the five generic skills (vertical slice
backend, feature slice frontend, RBAC from matrix, data anti-corruption mapping, batch port), a target parity
adapter kit, and must reach the benchmark parity threshold on at least one reference app.
