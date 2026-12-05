# 開発・検証資料 / Development and QA

通常の導入と運用は[利用ガイド](../manual.html)を参照してください。 Use the [user guide](../manual.en.html) for installation and daily operation.

## 構成とビルド / Components and builds

- [server](../../server) にAPI、送受信ワーカー、ゲートウェイ、Pocket IDのComposeとビルド入力があります。各サービスの定義は [compose.json](../../server/compose.json) と [compose.hub.json](../../server/compose.hub.json) を参照してください。
- [extension](../../extension) contains the unpacked Chrome extension. [manifest.json](../../extension/manifest.json) describes its entry points and browser requirements.
- [Private beta workflow](../../../.github/workflows/private-beta.yml) builds the service images and runs the Compose checks. See [the Compose QA script](../../../.github/qa/compose.py) for the automated checks.

From the extracted server directory, copy `.env.example` to `.env`, then build and validate the local images and Compose configuration.

~~~sh
docker compose -f compose.json config --quiet
docker compose -f compose.json build
~~~

## Verification

See the [2026-12-02 QA record](QA-20261202.md) for exact test conditions. The candidate was exercised on isolated Linux/amd64 with desktop Chrome. It completed fresh Google authorization and retained setup after recreation. Migration reused the V1-format state and imported one new message via IMAP. SMTP acceptance, one Gmail Sent copy and draft cleanup were confirmed. A separate recipient delivery copy, a QNAP host restart, and live DuckDNS certificate issuance and renewal remain unverified.

## ライセンス / Licenses

[GMBのMITライセンス](../../LICENSE) · [第三者ライセンス通知 / Third-party notices](../../THIRD_PARTY_NOTICES.md) · [サーバー側の通知 / Server notices](../../server/THIRD_PARTY_NOTICES.md) · [拡張機能の通知 / Extension notices](../../extension/THIRD_PARTY_NOTICES.md)
