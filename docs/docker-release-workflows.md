# Docker配布CIの運用

2026年12月5日の `v2.0.0-beta.1` は、旧CIの共通タグトリガーでV1向け検証に入り、βタグを拒否された。今回のCIはV1とV2のタグを分ける。公開中のイメージは [Docker Hub実測表](../DOCKER-HUB-INVENTORY.md) を参照。

## タグと起動条件

| Gitタグ | Docker Hubタグ | タグpush時 | 手動実行 |
| --- | --- | --- | --- |
| `v1.2.3` | `1.2.3`、`1.2`、`1`、`latest` | 検証後に公開承認待ち | 初期値は検証のみ |
| `v1.2.3-rc.1` | `1.2.3-rc.1` | 同上 | 同上 |
| `v2.0.0-beta.2` | `2.0.0-beta.2` と4種のサフィックス付きタグ | 検証のみ | 初期値は検証のみ |
| `v2.0.0-rc.1` | `2.0.0-rc.1` と4種のサフィックス付きタグ | 検証のみ | 同上 |
| `v2.0.0` | `2.0.0` と4種のサフィックス付きタグ | 検証のみ | 同上 |

V2はAPIの固定バージョンに加え、`-gateway`、`-pocket-id`、`-sender`、`-receiver` を付けた計5タグを使用する。Composeの記載も同じ5タグに揃える。V1の新旧比較はV1タグ間で行い、従来の固定タグ上書き拒否と安定版の巻き戻し防止を維持する。

## 公開承認とタグ保護

- V1は従来のタグpushから公開に進む経路と `dockerhub` の既存設定を維持する。V2の公開はmainで手動実行し、既存のGitタグと `publish=true` を選ぶ。V2の `dockerhub-v2` に **Required reviewers** を設定する。公開リポジトリなので個人GitHub Freeでも利用可能。本人を承認者にして **Prevent self-review** をオフにすれば、登録した本人が自分の実行を承認できる。承認画面の実操作は未検証。[GitHubのEnvironment設定](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) [承認手順](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments)
- V2用の `DOCKERHUB_V2_TOKEN` は `dockerhub-v2` に設定する。個人アカウントのPATは **Repo Read & Write** でpush可能。Deleteは不要。別PATにするとV2だけを失効できるが、repoやタグを指定した権限の分離はできない。固定タグの保護はDocker Hub側の不変設定が担当する。組織用OATやDocker OIDCはこの個人リポジトリの採用方式に含まれない。[Dockerトークン権限](https://docs.docker.com/security/access-tokens/reference/) [トークンの種類](https://docs.docker.com/security/access-tokens/)
- Docker Hubで **Specific tags are immutable** を選び、以下のV2用ルールを追加する。公開ジョブは書き込み前に公開APIからこの設定を確認する。V1の可変タグを含む全タグを不変化するとV1更新が止まる。[Docker Hubのタグ不変化設定](https://docs.docker.com/docker-hub/repos/manage/hub-images/immutable-tags/)

V2の公開ジョブは、承認者が設定されていなければ停止する。2026-12-06に `dockerhub-v2` の承認者とmainの許可ルールを保存し、Docker Hub APIでV2固定タグの不変化を確認した。既存タグを使った上書き拒否の試験は未実施。

```text
^2\.[0-9]+\.[0-9]+(-(beta|rc)\.[0-9]+)?(-(gateway|pocket-id|sender|receiver))?$
```

V2はタグのコミットをチェックアウトし、そのタグに同梱された生成済み `v2/server/context` を使う。Dockerfile・ビルドターゲットは `compose.json`、公開名は `compose.hub.json` と照合する。V2のソース一式を既定ブランチに複製する必要はない。新しい配布コミットを作る際は、従来の配布生成処理で、Gitが格納する改行形式と最終内容に合わせて `SOURCE_MANIFEST.json` を再生成する。

## 既存のβ.1を新CIで再検証する

1. レビュー後にCIの変更がmainに入ったら、**Publish Docker V2 release** をmainから手動実行する。
2. `tag=v2.0.0-beta.1`、`publish=false` を選ぶ。タグが指す `eb66d956a554196b790f4b760e997d952df9c614` が検証対象になる。β.1には改行の正規化と最終修正前の生成ハッシュが残っているため、このコミットに限りファイル一覧を確認のうえGit上の実体を使用する。
3. 現在のβ.1の5タグは既に公開済み。新CIの両CPU候補は既存マニフェストと異なるため、`publish=true` にしても上書きガードで止まる。arm64を配布するときは次のβ番号に進め、Compose、ZIP、イメージをその番号で揃える。

β.1の空ボリュームでは、受信が先に起動すると `/data/install/installation` がまだ存在せず `RECEIVE_REVIEW_REQUIRED` になる。この既存コミットの検証ではAPIを先に起動する。β.2以降はAPIの初期化とワーカーの読み込みを同じボリュームのロックで調整する。CIでAPI遅延、API単独再起動、空ボリュームでの一斉起動、永続データを再使用するホスト再起動の模擬を確認する。

## 部分公開からの復旧

公開を要求した実行で保存する `verified-v2-images` の保持指定は、アップロードから14日。GitHubの失敗ジョブ再実行は元の実行から30日以内。部分公開の再開は両方の条件を満たす間に行うため、成果物のアップロードから原則最大14日となる。実行画面で実際の有効期限を確認する。[ジョブの再実行期限](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)

公開前の各画面の設定は [管理者チェックリスト](docker-release-admin-checklist.md) を参照。

1. 失敗時は `verified-v2-images` が残っている同一実行の結果を開き、公開済みタグと `verified.json` を照合する。5タグが一致してからZIPやReleaseの公開へ進む。
2. 一致するタグだけが既に存在し、残りが未作成なら、同じ実行で **Re-run failed jobs** を使い、承認後に公開ジョブを再開する。成功済みの検証ジョブおよび同じOCIアーカイブを利用し、一致済みのタグはスキップ、未作成のタグだけを登録する。
3. Digestが一つでも異なる場合、または元の成果物が期限切れで取得できない場合は停止する。既存のタグは保持し、新しいバージョン番号を使用する。5タグはレジストリで一括確定できないため、途中状態は起こり得る。再ビルドでDigestが変わる場合があるため、新しい実行での作り直しは再開手順に使わない。

認証失敗・通信断・レート制限は失敗扱いとする。欠落判定はレジストリからマニフェストが存在しないと応答された場合に限る。
