# Docker配布CIのローカル検証

2026-12-06 JST。検証対象はV2の既存タグ `v2.0.0-beta.1`（`eb66d956a554196b790f4b760e997d952df9c614`）と、同タグの親である公開main `fba4cbd`。修正差分を公開mainにも適用できることをローカルで確認した。失敗した旧CIの注釈では、`docker-publish.yml` の検証がβタグを拒否していた。[旧CIの実行結果](https://github.com/sosboy-san/gmail_bridge/actions/runs/47472899623)

- 公開レジストリに対する匿名読み取りで全14タグのDigestを取得し、レジストリの実マニフェストをハッシュして照合した。V1安定版はamd64・arm64、既存β.1の5タグはamd64のみ。[公開タグ一覧](../DOCKER-HUB-INVENTORY.md)
- 既存テストを含む110件と、V2用の回帰テスト7件に合格した。タグ判定、承認保護、固定タグ名、Composeによるビルド定義、部分公開からの再開と競合時の停止を検証した。Ruff、actionlint、V1のCompose 4種とV2のCompose 2種の構文検査にも合格した。
- 空のβ.1で5サービスを一斉起動すると、受信が設定ディレクトリの生成前に開始し、要確認状態に入るケースを再現した。受信コンテナで初期化箇所を直接実行し、`/data/install/installation` の `FileNotFoundError` を確認した。β.1のCIにはAPIを準備してから送受信を起動する検証経路を設けた。
- 既存β.1の生成ハッシュは211件中142件が一致、62件がCRLF変換後に一致し、7件は全体をCRLFに変換しても一致しなかった。β.1のみファイル一覧を一致確認し、タグが指すGitの内容からビルドした。

## 両CPUのローカル候補

Docker Buildxが生成した5本のOCIインデックスについて、全件で `linux/amd64` と `linux/arm64` のマニフェストを確認した。最初のARM64 GatewayビルドではQEMU 8.2上のGoコンパイルが進まなくなったため停止し、QEMU 10.2.3で同じDockerfileを再ビルドした。V2のCIは再試験で使用したQEMUイメージをDigestで指定する。

| 対象 | ビルド | コンテナ試験 |
| --- | --- | --- |
| `linux/amd64` | 5/5成功 | 5/5成功 |
| `linux/arm64`（QEMU） | 5/5成功 | 5/5成功 |

各CPUのイメージを同じOCIアーカイブから読み込み、外部への通信を遮断したCompose環境で試験した。Gateway経由の初期設定画面、送信ワーカーの初期設定待機、受信ワーカーの状態更新、Pocket IDの公開鍵応答を確認した。arm64実機は未検証。

| サービス | ローカルOCIインデックスのDigest |
| --- | --- |
| API | `sha256:7c85e89cc50586fc20fbe9dd850cdd1100e61dba85e8bbe7e8891c32ad5b479e` |
| Gateway | `sha256:f0f5a126b875e8df1fdf6028a290c20e8fe9bba875c1182aa847ec403c10f3ee` |
| Pocket ID | `sha256:998dd38fd37dccefa34a6add36f31e2f37086e55c249ff769816d0106c78647e` |
| 送信 | `sha256:5c85f33b79e3505ec48c43c8fb1bb08ca7183a66467a3f805ac5e907afdbdfc8` |
| 受信 | `sha256:eebae166a4c142e8e1e0923a774bbb8ac43413c044a13ad7d9de5d277f2bb1ff` |

公開済みβ.1との匿名照合では5本ともDigestが異なり、公開の事前判定は全件を競合として拒否した。同じGitタグは検証に再利用できる。両CPU対応版の配布には新バージョンが必要。

## 公開前の残作業

- GitHubで両EnvironmentのRequired reviewersを設定する。V2のみ専用の公開トークンを用意する。Docker HubではV2固定タグに限定した上書き禁止を有効にする。[運用と復旧手順](docker-release-workflows.md)
- 検証はWSL2のローカルDockerで実施。GitHubの公開ジョブ、Docker Hubへの書き込み、実メールの配送とパスキーでのサインインは未実施。公開リリース、タグ、本番NASは変更していない。
