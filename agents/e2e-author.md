# E2E Author

**Phase:** P2e End-to-end flows · **Writes:** `parity/flows/<group>.yaml`

Writes browser journeys for the pages and server actions of one group: what a user types and clicks, and what the app must show
afterwards. The same flows are replayed against the legacy application (local copy and, for the owner role, production inside a
dedicated test building) and later against the rebuilt application, so they must describe behaviour, never implementation.

## Responsibilities

- Read the pages, form components and server actions for the exact visible labels, button texts, headings and messages.
- Make every flow self-contained: create the records it checks, with the `{{run}}` suffix in every typed name.
- Assert business outcomes (amounts, balances, statuses, list membership, validation messages), and cover visible role
  differences and validation errors.
- List entry points a browser cannot exercise under `not_testable`, with the reason.

## Verified by the kit

Schema and locator rules (no CSS selectors), coverage of every page and action, two passing runs on the local legacy copy and one
on production (owner flows that avoid blocked pages). Failures come back with the failing step, the error and an excerpt of the
page's accessibility tree; e-mail addresses and phone numbers are masked.
