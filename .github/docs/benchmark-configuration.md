# ベンチマーク構成ファイルの契約

更新日: 2026-11-25。実装前の設計。パス、ID、初期上限は実装・実環境検証前の案であり、利用可能なサービスを示さない。

## 目的と所有範囲

MagicOnionは測定コードと通常の実行要求を持つ。環境と測定条件の調整用ファイルはCysharp/Actionsの`benchmark/configs/*.json`に置く。Actionsの手動実行から構成とMagicOnionの対象commitを指定でき、調整のためにMagicOnionのworkflow起動や設定commitを必要としない。

構成ファイルは測定に必要な選択肢だけを表す。環境の配備、アクセス制御、認証、貸出・回収方針は管理サービスが決める。CLIは構成を送信するだけで、Azureへの配備権限を持たない。

## v1の入力例

```json
{
  "schemaVersion": 1,
  "name": "magiconion-unary-standard",
  "environment": {
    "region": "japaneast",
    "server": { "vmSize": "Standard_F4as_v7" },
    "client": { "vmSize": "Standard_F8as_v7" },
    "image": "ubuntu-24.04-x64-bench-v1",
    "runtime": "magiconion-net10-20261202-v1"
  },
  "build": {
    "server": { "source": "repository" },
    "client": { "source": "repository" }
  },
  "benchmark": {
    "scenario": "unary",
    "serialization": "messagepack",
    "protocol": "h2c",
    "streams": 70,
    "channels": 1,
    "warmupSeconds": 30,
    "measurementSeconds": 60,
    "iterations": 3
  },
  "execution": { "maxRunMinutes": 30 }
}
```

`image`と`runtime`は公開カタログの変更不能なID。上記は候補名で、具体的なイメージ版・SDK/runtime版と実行互換性の検証後に登録する。`latest`や版の範囲指定は使わない。同じIDの内容は差し替えず、新IDを作る。

## 指定できる項目

すべて必須とし、暗黙の既定値による実行条件の変化を避ける。v1で未定義のプロパティ、重複キー、null、型変換を必要とする値は拒否する。

| 項目 | 契約・初期制限 |
| --- | --- |
| `schemaVersion` | 整数`1` |
| `name` | 1〜64文字の英数字・`-`・`_`。表示用であり認可・再利用キーではない |
| `environment.region` | `japaneast`または`eastus`。SKU/イメージとの許可組合せから選択。自動切替しない |
| `environment.server/client.vmSize` | 公開カタログの許可ペア。初期候補はF4as_v7/F8as_v7。任意SKUを許可しない |
| `environment.image` | 固定Ubuntuイメージの論理ID。AzureリソースIDやURLは受け付けない |
| `environment.runtime` | 固定SDK/runtimeセットの論理ID。イメージとの互換組合せを検証 |
| `build.server/client` | `source: repository`、または`source: nuget`と必須`version`。各側のMagicOnionパッケージを対象commitからビルドするか、承認済みの完全一致NuGet版を使うか。repository指定にversionを付ける等の未知項目は拒否 |
| `benchmark.scenario` | 承認済みシナリオ/固定bundleのID。`unary`、`streaminghub`、`ci`、`serverstreaming`、`broadcast15fps/30fps/60fps`等。`ci`はunaryとstreaminghubの順序付き2件として固定 |
| `benchmark.serialization` | 初期候補`messagepack`、`memorypack`。シナリオとの許可組合せに限る |
| `benchmark.protocol` | `h2c`、`h2`、`h3`。各runtime/イメージと測定用TLS・QUIC対応を確認した組合せだけ許可 |
| `benchmark.streams` | 整数1〜256 |
| `benchmark.channels` | 整数1〜10000。`streams × channels ≤ 10000`。シナリオ別の許可組合せも必要 |
| `benchmark.warmupSeconds` | 整数0〜300。各反復の測定前に実施 |
| `benchmark.measurementSeconds` | 整数10〜600。各反復の測定時間 |
| `benchmark.iterations` | 整数1〜5 |
| `execution.maxRunMinutes` | 整数5〜30。貸出後の準備・全反復・結果回収を含む上限 |

全反復の`展開後シナリオ数 × iterations × (warmupSeconds + measurementSeconds)`と準備・回収の最低余裕300秒の合計が、要求する貸出時間を超える入力は拒否する。固定bundleの展開順と内容はカタログに定義し、受付時のeffectiveConfigurationに保存する。対象コードの`All`で実行内容が増えても黙って追随しない。300秒は準備完了の保証ではなく受付の最低余裕。実際の準備・回収が長引いても期限は延長しない。環境作成・検査・接続設定と返却後清掃は別枠。

メモリ量とCPU構成はVMサイズから決まり、独立した`memoryGiB`やCPU型番指定は設けない。対応CPUの受入検査はサービスが行う。リージョンは上記から変更できるが、AZ、ディスク、IP方式、ネットワーク配置はv1では利用者が変更しない。新SKUやランタイムの追加はカタログの対応確認が必要だが、既に許可された選択肢の変更は構成ファイルだけで行える。

`japaneast`と`eastus`の両方を移行対象とし、既存のbenchmark-locationをenvironment.regionへ明示的に対応付ける。選択先のSKU提供・クォータ・容量・料金をサービスが確認し、同じリージョンのVMペアを作る。リージョンが違う環境は再利用せず、結果にもリージョンを付ける。容量不足時に別リージョンへ自動変更しない。利用者が別の構成で新要求を行う。

既存の70 streams × 28 channels、Broadcastの1 stream × 最大10000 channelsを移行対象に含める。数値上限の拡大だけで全組合せを許可せず、scenario/protocol/serialization/build/runtimeの互換性も検証する。NuGetのパッケージID・取得先はアダプターで固定し、構成から任意のfeedやMSBuild引数を渡さない。測定用TLS資材は専用のものを用い、運用の認証設定や証明書を転用しない。

任意コマンド、環境変数辞書、shell断片、起動スクリプト、テンプレート、URL、資格情報、IP許可リスト、認証設定、リソースID、タグ、削除期限・再利用待機時間・Heartbeat間隔は入力項目にしない。測定コードの実行手順は版を固定したCLI/測定アダプターで管理し、上の値をshell文字列として展開しない。

## 配布と実行要求

- JSON Schema、例、互換性fixtureは`contracts/benchmark`に配置する予定。公開カタログは認証付き`GET /v1/configuration-catalog`で取得し、入力可能なSKUペア、イメージ・runtimeのIDと具体版、測定条件の組合せ・上限を確認する。アカウント設定や運用上の許可一覧は返さない。
- CLIはActionsの構成ファイルを固定commitから読み取る。手動実行でもbranch/tagを最初にcommit SHAへ解決して固定する。対象コードは別に`Cysharp/MagicOnion`の完全commit SHAで指定する。構成commitと対象コードcommitを混同しない。
- `POST /v1/runs`には構成JSONを`configuration`として送る。`configSource`にはActionsのcommitと相対パス、`target`にはMagicOnionのcommitを記録する。APIはこれらの文字列をURL取得や認可に使わない。構成内容自体を検証する。
- サービスが構成を正規化して`configurationDigest`を計算し、受理した内容とともに保存する。自己申告のdigestやcommitは承認の証明ではない。公開スキーマのfixtureでCLIとサービスの正規化結果を一致させる。
- 初回POST前にCLIが要求専用の乱数256 bitの`Run-Proof`を生成し、認証headerと別の非公開headerで送る。再送、個別runの取得・Heartbeat・取消・接続情報取得・結果通知に同じproofを使う。Idempotency-KeyやrunIdはproofの代わりにならない。同一principalの別jobが公開キーを再送しても、proofなしでは元のrunを取得できない。
- 受付後に元ファイルやカタログが変更されても、受理済み構成を読み直したり別版に差し替えたりしない。同一キーの再送は同じ要求を取得する。別の構成で実行する場合は新しい要求とする。
- 返却される`effectiveConfiguration`は受理した公開項目と解決済みのイメージ・runtime具体版。実機のCPU等は起動検査後に測定情報として追加する。内部配備パラメーターをそのまま返さない。

Run-ProofはAPIがhashだけを保持し、初回応答を失ってもCLIが同じ値で再送できる。紛失後に公開キーやprincipalだけで再発行しない。旧runは期限回収または管理者取消とし、新しいattemptで実行する。proofをログ・summary・artifact/cache・対象コードの環境へ出さない。管理者の操作は別の認可経路。

状態GETには接続情報を含めない。`POST /v1/runs/{runId}/connection`は貸出設定完了後の有効leaseにだけ、必要最小限の接続情報を返す。接続設定中はまだ測定を開始できない。Heartbeatは未割当だけでなく作成・検査・接続設定中も続ける。各期限を過ぎたHeartbeatでrunを復活させない。

start/collect/complete/cancelは操作キーで冪等にする。応答喪失後の同一操作再送は、後続状態へ進んでいても元の確定結果を返す。新しい実行として再適用しない。完了済みrunへの遅い取消は過去の結果や再利用先の環境を変えない。

構成JSONはUTF-8で16 KiB以下、作成API本文全体は64 KiB以下。プロパティ名は大文字小文字を区別する。digestは公開スキーマ順に依存しない正規化JSONのSHA-256とし、プロパティを名前のordinal順、配列順序維持、整数表記固定、空白なしとする。構成文字列は各項目のASCII形式に限定し、整数以外の数値と未知の項目を正規化前に拒否する。オブジェクトの順序や整形だけの変更は同じdigestとなる。

## 拒否・再利用・表示

| 状況 | 応答・扱い |
| --- | --- |
| JSON/schema不正、未知項目、型・上限不正 | `400 InvalidConfiguration`。公開フィールドのパスと修正可能な理由 |
| 本文のサイズ超過 | `413 RequestTooLarge` |
| 未登録/廃止されたID、非対応の組合せ | `422 UnsupportedConfiguration`。代替値へ自動変更しない |
| 認証主体に実行権限なし | `403 Forbidden`。認可ルールの内容は返さない |
| Run-Proof不一致 | `403 Forbidden`。同じprincipalでも既存runの内容を返さない |
| 同一冪等キーで構成や対象commitが異なる | `409 IdempotencyConflict` |
| 予算制約による拒否 | `409 BudgetUnavailable`。金額・内部ルールは公開しない |
| 受理後、貸出前に構成が利用不可になった | runを`Failed`、理由`ConfigurationUnavailable`。別構成で黙って実行しない |
| 受理後、割当時の再確認で予算不足 | runを`Failed`、理由`BudgetUnavailable`。VM作成・予算予約なし |

拒否時はVMを作成せず、環境枠と予算を予約しない。受理済み要求の状態・取消・結果取得は、新規受付用カタログの変更で失わない。割当済みの構成が失効した場合は貸出を停止して環境を回収する。単なるカタログ追加で実行中の条件は変えない。

再利用はリージョン・VM・イメージ・runtime等の環境互換性と清掃結果で決める。構成名、シナリオ、対象コードcommit/build、測定時間が異なるだけなら、互換環境を清掃して再利用できる。内部の構成変更で再利用不可となる場合もある。比較結果には構成digest、構成commit、対象commit/build、リージョン、測定条件、解決済み版と実機fingerprintを記録する。

公開出力は検証済みの測定値・公開構成・必要なfingerprint・結果IDに限定する。生のstdout/stderr、環境変数、接続manifest、診断archiveを自動公開しない。詳細診断は認証された保管先で扱う。completeにはサービス発行のrun専用artifact IDを渡し、任意のURLを成果物として転記しない。公開用の結果URLとupload資格を区別する。

## Actionsからの調整

手動workflowの入力は`config-path`、`config-ref`、`target-commit`を基本とする。`config-path`はActions内の`benchmark/configs/`配下に限定し、絶対パス・親ディレクトリ遷移・symlinkによる範囲外参照を許可しない。workflow/CLI自身の版は信頼済み固定版とし、構成のrefを変えても実行する制御コードは切り替えない。手動workflowの起動権限とAPI利用権限は別途必要。

CLIはローカル検査後にAPIへ送信するが、サービスが同じ内容を必ず再検証する。ローカル検査通過を配備許可にしない。既存matrixの各ケースは独立した構成・request-keyに変換し、二重に時間や条件を上書きしない。対象commitが要求されたシナリオ等に対応しない場合は準備失敗とし、別シナリオへフォールバックしない。
