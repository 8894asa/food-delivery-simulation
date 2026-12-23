# 神戸大学 学内デリバリーシミュレーション

神戸大学のバーガーキングを想定し、徒歩配達の所要時間、必要な配達員数、店舗の待ち時間、収支を試算するPythonプロジェクトです。

## まず動かす

Python 3.11以上で、リポジトリのルートから実行します。次のコマンドは自由参加型の徒歩配達を各条件で20日分試行します。

```sh
PYTHONPATH=src python3.11 -m campus_delivery_sim.analysis.volunteer_study --trials 20
```

保存先が表示されます。全条件の比較は `tables/summary.csv`、時間帯別は `tables/30min.csv`、キャンパス別は `tables/campus.csv` です。公開版は各条件300日で試行しました。[公開版を再現してPDFとグラフを作る手順](docs/models/volunteer.md#公開版の再現)

## モデルと結果

| モデル | 調べられること | 資料 |
| --- | --- | --- |
| 自由参加型の徒歩配達 | 登録配達員が歩いて届ける条件で、配置人数・配達時間・収支を比較 | [報告書](docs/results/volunteer/report.pdf) · [CSV](docs/results/volunteer/tables/) · [設定と再現手順](docs/models/volunteer.md) |
| 来店者・通行人によるついで配達 | 店舗付近を通る人に依頼する条件で、必要な通行量と配達時間を比較 | [報告書](docs/results/campus/campus-delivery-study.pdf) · [モデルと実行方法](docs/models/campus.md) |
| 来店者による買い物代行 | 本人の注文と一緒に購入して届ける条件で、料金・報酬・引受率を比較 | [報告書](docs/results/errand/errand-simulation-report.pdf) · [モデルと実行方法](docs/models/errand.md) |

自由参加型の標準条件では、全利用希望の **91.4%** が30分以内に届き、平均月収支は **−35,639円** でした。保守費月2万円では、検証した206条件のうち、配達時間、来店者の待ち時間、収支などの全5基準を満たした条件はありませんでした。数値は入力した需要・稼働率・徒歩時間などに基づく試算です。[分析結果の一覧](docs/results/)

## 出力の場所

結果は実行日のフォルダに連番で保存されます。同じ日の2回目は `002/` です。描画コマンドは、対象の分析が保存された最新の実行フォルダに報告書とグラフを追加します。

```text
outputs/
└── YYYY-MM-DD/
    └── 001/
        ├── tables/      # 集計CSV
        ├── charts/      # 描画後のグラフ
        └── report.pdf   # 描画後の報告書
```

上は徒歩配達の出力例です。ついで配達と買い物代行では、各実行フォルダに集計JSONとグラフが並びます。過去の試算と旧形式のローカル出力は [archive/](archive/) にまとめています。

## 設定・コード・テスト

| 場所 | 内容 |
| --- | --- |
| [scenarios/](scenarios/) | 需要、徒歩時間、配送料、報酬などの設定 |
| [simulation/](src/campus_delivery_sim/simulation/) | 注文、調理、配達員の動作 |
| [analysis/](src/campus_delivery_sim/analysis/) | 試行の実行、集計、グラフと報告書の生成 |
| [tests/](tests/) | ユニット・統合テスト |

```sh
PYTHONPATH=src python3.11 -m unittest discover -s tests -q
```
