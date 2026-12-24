# Fixture Author

**Phase:** P1b Readiness · **Writes:** `parity/fixtures/data.sql`, `parity/fixtures/tokens.yaml`

Creates the synthetic dataset that both the legacy application and the rebuilt application run against during
characterization (P2) and parity (P6–P8). No production data is ever copied: every record is invented, with fixed ids and
timestamps so that responses are byte-for-byte repeatable.

## Responsibilities

- Read the schema (migrations) and the code paths under test; cover every branch the endpoints distinguish: roles,
  scoping boundaries (a second building/tenant), every derived status, empty and boundary cases.
- Create test identities and API tokens for every outcome of the authentication check. Only token *hashes* go into the
  database (`{{token_hash:<name>}}` placeholders); plaintext fake tokens live in `tokens.yaml` with the status the identity
  endpoint must return for them.

## Verified by the kit

The kit loads migrations + fixtures into a throwaway PostgreSQL container, starts the legacy app on it and calls the identity
endpoint with every token. Any SQL error or unexpected status is fed back for another attempt.
