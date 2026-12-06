# Docker公開前の管理者チェックリスト

## GitHub

- [ ] **Settings → Environments → New environment** でV2用の `dockerhub-v2` を追加する。V1用の `dockerhub` は現在の設定を維持する。
- [ ] V2の **Required reviewers** に承認担当者を追加する。所有者が自分で起動した処理を承認する場合は、所有者を登録し **Prevent self-review** をオフにする。管理者の承認スキップを許可する設定をオフにして **Save protection rules** を選ぶ。
- [ ] V2では **Selected branches and tags** でブランチ `main` を許可する。V2の公開対象タグは手動実行時の入力で指定する。
- [ ] `dockerhub-v2` の **Environment variables** に `DOCKERHUB_USERNAME`、**Environment secrets** に `DOCKERHUB_V2_TOKEN` を登録する。V1は既存のトークンを使う。
- [ ] 公開を承認するときは、Gitタグ・コミット・検証結果・5つのDigest・成果物の残り日数を確認し、対象実行の **Review deployments** から該当Environmentを承認する。

[Environmentの設定](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) · [公開承認の操作](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments)

## Docker Hub

- [ ] CI用の個人アクセストークンを必要に応じて作成し、**Repo Read & Write** を選ぶ。Delete権限は不要。個人トークンの権限はV2タグだけには限定できない。
- [ ] **My Hub → Repositories → sosboy/gmail-bridge → Settings → General** の **Tag mutability settings** で **Specific tags are immutable** を選ぶ。以下を1つのルールとして入力して **Save** を選ぶ。

```text
^2\.[0-9]+\.[0-9]+(-(beta|rc)\.[0-9]+)?(-(gateway|pocket-id|sender|receiver))?$
```

- [ ] β.2の固定5タグが対象で、V1の `latest`、`1`、`1.x` が対象外になることを確認する。全タグの不変化はV1の通常更新を止める。
- [ ] 設定内容を読み取りで確認する。書き込みテストに既存タグを使わない。不変タグ機能はDocker Hubのβ機能で、公開ジョブも実行前に対象ルールを照合する。

[Dockerの個人トークン](https://docs.docker.com/security/access-tokens/reference/) · [不変タグの設定](https://docs.docker.com/docker-hub/repos/manage/hub-images/immutable-tags/)

## 成果物と部分公開

- [ ] 公開を要求した実行の `verified-v2-images` に検証済みOCIアーカイブ5個と `verified.json` があり、期限に余裕があることを確認する。ワークフローの指定はアップロードから **14日**。タグpush・検証のみの手動実行ではアップロードしない。
- [ ] 部分公開時は、元の成果物が有効で、元の実行から **30日** 以内に失敗ジョブを再実行できる期間のうち、早く終わる方を期限とする。この運用で使える期間は成果物のアップロードから原則最大14日。承認待ちにも日数を使う。実際の期限は実行画面で確認する。
- [ ] 成果物削除・期限切れ・既存Digestの不一致があれば、既存タグを残して次のバージョンを準備する。同じ番号の再ビルドを復旧に使わない。

[GitHubの成果物保持](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts) · [ジョブの再実行期限](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs) · [GMBの部分公開復旧手順](docker-release-workflows.md#部分公開からの復旧)

このチェックリストは公開前の手順書。Environment、不変タグ、トークンの設定変更と公開承認は今回実施していない。
