# Gmail Bridge 2.0.0-beta.1

> **Beta notice**
> Setup and mail delivery may vary by environment in this beta. Test sending and reception with a mailbox you can check before switching your everyday setup. Back up your configuration and data before migrating from V1 or updating.

A self-hosted release for personal use with extension v0.4.39.

- Send from an external address in Gmail's compose window. After canceling a send, you can send again from the same draft.
- Share Drive links in an outgoing message with its recipients only where needed.
- HTTPS devices can reconnect after a temporary network interruption while their sign-in remains valid.
- If a draft remains after SMTP acceptance, retry cleanup from the notification or draft row.
- The management UI and notifications use the GMB name and matching envelope icons.
- The server ZIP includes a Docker Hub Compose file. See the [Docker Hub installation instructions](docs/manual.en.html#hub-start).
- Shared settings are initialized atomically. The receiver no longer requests a write lock every time it opens an initialized settings database.

[User guide](docs/manual.en.html) · [QA record and coverage gaps](docs/developer/README.md#verification)
