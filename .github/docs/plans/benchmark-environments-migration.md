# ベンチマーク実行経路の更新計画

更新日: 2026-12-02。独立CLIとv2 Action/workflowを実装・ローカル検証。既存ADE workflowとMagicOnion側は未変更。

## 成果物名とランタイムの分離（2026-12-02）

成果物表示名は `magiconion-net10-20261202-219e76a`。ビルド日（Asia/Tokyo）を梱包時に別metadataへ記録し、発行APIへ渡す。ランタイムは管理Webの別欄に `.NET 10.0.15` と表示する。内部構成IDは `aspnetcore-10-0-15-linux-x64-v1` に整理。Blob名は引き続きSHA-256で、完全commitと内容digestによる照合は変更しない。旧パッケージの日付は推測せず不明とする。同一内容の再発行では最初のビルド日を維持する。

## 現在地

- `src/BenchmarkCtl`と単体試験を追加。要求前のproof/キー保存、状態/接続準備待ち、heartbeat、開始、結果照会/公開projection保存、完了、取消/同一receipt再開を実装。
- GitHub adapterはOIDC交換と更新、独立CLIの監督だけを担当。構成のcheckoutと制御コードの承認SHAを分離し、対象MagicOnionコードは実行しない。
- reusable/manual v2 workflowは、main・保護Environment・明示有効化を前提とする。発行と実行は標準のGitHub-hosted `ubuntu-24.04` で動き、別々のOIDC資格を使う。手動workflowは発行完了後に実行へ進む。execution reusable単独の呼出しは発行済み成果物が必要。既存ADEの切替と実OIDC接続は未実施。
- managed実行ではVMプロセスと結果保存をサービスが監督する。CLIはRunning→Collectingを待ち、保存済み結果を取得する。旧設計のRunnerからVMへ接続する方式は採用しない。
- 公開側だけで実行可能なHTTP fake試験とOIDC adapter試験を追加。要求応答/開始/完了の応答喪失、準備中取消、結果未保存/不一致、proof維持、別requestの再開拒否を確認。
- 旧設定196件は、固定SHAの `benchmark/legacy-inventory.json` から必要な設定を復元する方式に集約した。個別ファイルと同じ設定ID・内容を維持し、計画・発行・実行で共通の読み取り処理を使う。
- 成果物の梱包・発行はBenchmarkCtlの `pack` / `publish` に移した。比較版・manifest・SHA-256・発行API契約を維持し、発行ジョブでEntraトークンを取得する。VMのゲストヘルパーのC#化は別作業。
- 次: 既存のloader/matrix・実行許可/進捗表示との互換、全既存測定条件の対応表。実GitHub/Azure認証・実VMとのE2E、本番切替は未実施。

利用・検証方法は[BenchmarkCtl](../../../src/BenchmarkCtl/README.md)と[実行API契約](../../../contracts/benchmark/execution-api.md)を参照。

## build/upload接続（2026-12-02）

手動起動をbuild→publish→executeへ接続した。ビルドと発行は別のGitHub-hostedジョブで実行し、発行だけに発行用EnvironmentのOIDCを付与する。最大16個の構成を検査し、同一commit/runtimeのビルドを共有する。設定/manifest/対象commit/runtime/digest不一致は拒否し、発行が失敗したら実行しない。

固定runtime構成IDは `magiconion-net10-20261202-v1`。日付は構成版の定義日であり毎日更新しない。成果物の識別にはcommitとdigestを用い、GitHubの受渡し名にはprofile/commit/run/attemptを含める。旧sample IDは新しい構成へ移行し、旧発行記録の内容は変更しない。公開/管理側のfixtureと正規化digestを同期した。

ローカル検証: CLI10件、Python package/upload/workflow9件・OIDC adapter4件、seiton4ファイル0 issues（既存のlocal action参照1件抑制）。実MagicOnionのServer/Clientをbuildし、ローカルAPIへ発行→要求→模擬実行/結果保存→完了を確認。管理Webで新profileと対象commitを検索し、両ファイルの内容一致を確認した。実buildにはNuGet脆弱性情報取得失敗の警告があり、クラウドVMでの測定や実OIDCを検証したものではない。

GitHub受渡しの保持は1日。既存Azure保持とは別。Actions手動mainでの接続を先行し、MagicOnion自動起動/既存loader互換は次工程。既存ADEは未切替。実OIDC・GitHub job間受渡し・クラウド実行は未検証。

## 公開側の構成

MagicOnionはCysharp/ActionsのActionを呼び出す。Actionは独立したベンチマーク用CLIを起動し、認証された実行APIを通して環境を要求する。CLIのソース・ビルド・配布・利用手順はこのリポジトリ内で完結させる。

| 配置案 | 責務 |
| --- | --- |
| `src/BenchmarkCtl` | 独立CLI。要求・待機・Heartbeat・実行監督・結果回収・取消 |
| `src/BenchmarkCtl.Tests` | CLIの契約・停止・再送試験 |
| `contracts/benchmark` | 実行APIの公開契約、JSON例、互換性fixture |
| `benchmark/configs/*.json` | 公開測定構成。リージョン、VMペア、固定イメージ/runtime、ビルド選択、測定条件 |
| `.github/actions/benchmark-run` | CLI取得・起動、OIDC接続、GitHub入力/出力の変換 |
| `.github/workflows/benchmark-execute-v2.yaml` | 既存matrixと新しい実行経路の接続 |
| `.github/workflows/benchmark-manual-v2.yaml` | Actionsから構成と対象commitを指定する調整用の手動実行 |

上記のCLI/試験/config/Action/reusable/manual workflowは実装済み。既存`src/CysharpActions`へベンチマーク実行管理を追加せず、別の実行ファイルとして配布する。CLI本体はGitHub環境変数やGitHub APIを必須とせず、明示入力とJSON出力・終了コードを契約とする。

入力項目と検証・固定方法は[構成ファイルの契約](../benchmark-configuration.md)を参照する。Bicepやアクセス設定は構成ファイルに持たせず、管理サービスが配備を担う。Actionsの`workflow_dispatch`から構成ref/pathとMagicOnionの対象commitを指定して試行でき、通常の調整でMagicOnionのworkflow起動や設定変更を必要としない。

## Actionsの責務

- 小さな`.github/actions/benchmark-run`で、このリポジトリが配布する独立CLIの取得・起動とGitHub OIDC認証の接続を行う。
- workflow/matrixをCLI入力へ変換し、CLIのJSON出力をGitHub output/summaryへ反映する。CLI本体にGitHub環境変数やAPIを必須とさせない。
- VMの接続先と測定プロセスの監督は管理サービスが扱い、CLIは要求・進捗・保存結果を扱う。Actionアダプターで環境状態の判断・Heartbeatループ・回収処理を重複実装しない。
- 環境作成・再利用の判断と、Runner喪失後を含む削除・再試行は管理サービスが担う。実行APIの接続設定だけで利用でき、サービス実装のソース取得やビルドを必要としない。
- 既存loader/config変換、実行許可判定、進捗表示は維持する。測定内容はMagicOnionに残す。
- MagicOnion向けの接続を先に完成させ、他のベンチマークへの汎用化は後回しにする。

## 移行時の制約

- 最初は`benchmark-execute-v2.yaml`を追加して明示選択。既存ADE経路を一度に置換しない。
- 独立CLI/profileの版を固定し、このリポジトリでの配布からMagicOnionでの取得・起動まで検証する。既存CysharpActions binaryへ混載しない。
- 公開API契約とmock等を使い、CLIの試験を公開側だけで実行可能にする。
- 構成のschema/公開カタログ/正規化digestのfixtureを追加する。未知項目、重複キー、上限、非対応組合せ、同一キーでの構成変更を検証する。
- 構成refはcommitに固定し、CLI/workflowの信頼済み版と分離する。手動実行でMagicOnionの対象commitを固定したまま構成を変えられることを確認する。
- 現行のeastus/japaneast、H2/H3、CI/ServerStreaming/Broadcast、70×28/1×10000接続、NuGet client/server比較を変換表で照合する。最初の疎通がh2cの1ケースだけでも、他の既存条件を落としたまま本番移行完了としない。
- Run-Proofを初回送信前に生成し、応答喪失時の再送にも使用する。公開request-keyだけで別jobのrunを取得・取消できないことを検証する。
- 作成・検査・接続設定中もHeartbeatを送り、貸出設定が完了するまで測定を開始しない。start/collect/completeの応答喪失は同じ操作キーで回復する。
- Runnerでは承認SHAの制御コードだけを実行する。対象commitのビルドは別の資格を持たないbuild経路、測定はVMへ分離する。対象コードへAPI資格を継承せず、生ログ/診断archiveは自動公開しない。
- request-keyにworkflow attemptと全matrix軸を含め、応答喪失の再送で重複作成しない。
- キャンセル時の通知はbest effort。Runner喪失後の回収はAzure側が担う。
- job timeoutは環境作成・待機・検査と実行を含める。再利用待機のためにRunnerを残さない。
- 旧cleanupは旧ADE環境がなくなるまで維持する。新基盤の回収対象と混ぜない。
- 実装時に`README.BENCHMARK.md`を新旧両経路の説明へ更新し、撤去後にADE固有入力を整理する。
- 公開ログ・summary・成果物は測定に必要な項目だけを出力する。APIの内部エラー本文、管理用接続先、資格情報をそのまま転記しない。通常・失敗・取消時の出力に加え、配布物とそのメタデータも公開してよい内容か確認する。
