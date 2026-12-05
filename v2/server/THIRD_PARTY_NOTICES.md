# Third-party notices — beta preparation

This inventory is preparation for distribution. It is not a replacement for the upstream license texts or a license grant for this project's own code.

| Component | Pinned version | License / source |
| --- | --- | --- |
| InboxSDK core | 2.2.35 | MIT OR Apache-2.0; https://github.com/InboxSDK/InboxSDK |
| oauth4webapi | 3.8.8 | MIT; extension/vendor/oauth4webapi.LICENSE.md |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| cffi | 2.1.1 | MIT-0 |
| pycparser | 3.12 | BSD-3-Clause |
| google-auth | 2.62.0 | Apache License (installed wheel classifier) |
| pyasn1 | 0.6.5 | BSD-2-Clause |
| pyasn1_modules | 0.4.2 | BSD (installed wheel classifier; preserve exact bundled text) |
| waitress | 3.0.2 | Zope Public License (installed wheel classifier) |
| gmail_bridge v1 receiver | v1.1.1 / 7c34c839d8bf5fbbee432672c9f98c2591f75fad | MIT; vendor/gmail_bridge_v1/LICENSE |
| google-api-python-client (optional receiver) | 2.200.0 | Apache-2.0; upstream v1 dependency, optional local receiver requirements |

Python versions and metadata above were checked against the locally installed wheels and deploy/requirements-nas.lock. Retain each wheel's dist-info license texts in the image/distribution; metadata alone is not the license text.

2026-11-08 receiver integration: upstream app/ files are retained without source edits under vendor/gmail_bridge_v1/. UPSTREAM.json records the exact commit and per-file SHA-256. This stage does not change the deployed NAS image or its dependency lock. Before packaging the receiver, include this license, the pinned source files and the optional Google API SDK/transitive notices in the reviewed image.

InboxSDK App ID: sdk_GmailBridge2_6c5d573ec1. The vendored SDK error reporter is disabled and pageWorld's source map reference is removed; see extension/inboxsdk-probe/vendor-manifest.json for upstream and modified hashes. Do not describe the modified bundle as byte-identical to upstream.

2026-11-07: InboxSDK's COPYRIGHT.txt and both LICENSE-MIT.txt / LICENSE-APACHE.txt were collected from the official repository into extension/product/licenses/. The unified candidate bundles these under licenses/inboxsdk/, records upstream blob IDs, and retains oauth4webapi's license under vendor/LICENSE.md. See docs/unified-extension-local-results.md. Before public release, complete the bundled transitive-code notices audit. Preserve Python dependency notices and the base image's own notices; do not copy OAuth client files, tokens, tests' private fixtures or NAS data into packages.
