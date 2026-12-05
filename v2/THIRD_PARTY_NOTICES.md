# Third-party components

GMB code is licensed under [MIT](LICENSE). The components below retain their respective licenses and copyright notices.

The V1 receiver in `server/context/vendor/gmail_bridge_v1` includes its MIT license and `UPSTREAM.json` provenance. The extension includes InboxSDK 2.2.35 copyright and MIT/Apache-2.0 license texts under `extension/licenses/inboxsdk/`, its upstream bundle manifest, and the oauth4webapi license under `extension/vendor/`. See the [extension notices](extension/THIRD_PARTY_NOTICES.md).

The Docker build installs the dependencies pinned in `server/context/requirements-nas.lock` and `server/context/requirements-receive.lock`. It uses pinned Python, Caddy and Pocket ID base images and builds Caddy with an MIT GMB adapter and MIT libdns/duckdns pinned in `server/context/Dockerfile.gateway`. Retain the licenses and notices that ship with those dependencies and base images if you distribute built images.
