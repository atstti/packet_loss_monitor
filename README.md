# Packet Loss Monitor

パケットロスとレイテンシを継続測定するデスクトップアプリです。Python 標準ライブラリ（Tkinter）だけで動きます。

- Python 3.9 以上（Windows / macOS は python.org のインストーラ版。Tkinter が同梱されています）
- Windows / macOS / Linux 対応。日本語版 Windows の ping 出力（cp932）にも対応

## 起動

```bash
python packet_loss_monitor.py
```

（`python -m plmon` でも起動できます。Windows でコンソールを出したくない場合は `pythonw packet_loss_monitor.py`）

## 測定方式

| 方式 | 内容 | 入力例 |
|---|---|---|
| ICMP | OS 標準の `ping` を1回ずつ実行 | `8.8.8.8` / `example.com` / `2001:db8::1` |
| TCP | 指定ポートへの接続（3-way handshake）時間。管理者権限不要で、ICMP が遮断された環境向け | `example.com:443` / `[2001:db8::1]:443` |

- ポート指定は TCP のみです。ICMP で `host:port` を入力するとエラーになります。
- TCP は名前解決を5分間キャッシュし、接続時間だけを測ります（DNS の時間は含みません）。
- ロスの理由（timeout / unreachable / dns / refused など）を自動ログに記録します。
- TCP で「接続拒否（refused）」が返った場合もロスとして数えます（ポートが閉じている）。

## 主な機能

- **ターゲットごとの設定**: 間隔・タイムアウトを個別に設定できます。一覧で行を選ぶと値が入力欄に入り、「選択に適用」で変更できます（測定中でもすぐ反映）。
- **アラート**: 直近N回の損失率がしきい値以上になると、デスクトップ通知・画面上部の赤いバナー・行のハイライトで知らせます。しきい値の半分未満まで下がると「復旧」になります（しきい値付近でのバタつき防止）。履歴は「アラート履歴」で確認できます。
  - 通知手段: Windows = トースト通知（使えない環境ではタスクトレイのバルーン）、macOS = 通知センター、Linux = `notify-send`
- **自動ログ**: 「日付ごとにCSV保存」をオンにすると、全測定結果を `packet_loss_YYYY-MM-DD.csv` に、アラートを `packet_loss_alerts_YYYY-MM-DD.csv` に追記します。日付が変わると自動で新しいファイルになります。Excel でそのまま開けます（BOM 付き UTF-8）。保持日数を指定すると、それより古いログを削除します（0 = 削除しない）。
- **設定の保存と復元**: ターゲットと各種設定は変更時と終了時に自動保存され、次回起動時に復元されます。「ファイル」メニューから JSON のエクスポート／インポートもできます。「設定 → 起動時に測定を自動開始」で、起動直後から測定できます。
  - 保存先: Windows `%APPDATA%\PacketLossMonitor\config.json` / macOS `~/Library/Application Support/PacketLossMonitor/config.json` / Linux `~/.config/packet-loss-monitor/config.json`
- **グラフ**:
  - 表示範囲は「回数（直近60〜600回）」と「時間（直近1〜180分）」を切り替えられます。時間表示では横軸が時刻になり、測定を止めていた区間は線が途切れます。
  - 「全ターゲットを重ねる」で全ターゲットを1枚に重ねて比較できます。ロスはプロット上部の帯にターゲットの色で表示されます。凡例をクリックすると表示／非表示を切り替えられます。

## 安全面

- ホスト名は検証し、先頭が `-` のもの（`-c 100` など、コマンドのオプションとして解釈されるもの）や空白・記号を含むものは拒否します。手で編集した設定ファイルから読み込む場合も、同じ検証をします。
- ping はシェルを介さず、引数リストで実行します。通知のタイトルと本文も、コマンド文字列に埋め込まず環境変数や引数で渡します。
- 測定・ログ書き込み・通知・CSV 保存はすべてバックグラウンドスレッドで行います。UI スレッドは 0.5 秒ごとに統計を読んで描画するだけです。

## 構成

```
packet_loss_monitor.py  起動スクリプト
plmon/
  core.py     入力検証、ping / TCP 測定、統計 (Stats)、測定スレッド (Target)
  alerts.py   しきい値判定 (AlertMonitor)、デスクトップ通知
  csvlog.py   CSV 保存、日付ローテーションの自動ログ (DailyCsvLogger)
  config.py   設定 JSON の検証・保存・読み込み
  graph.py    グラフ用の計算（目盛り、表示範囲の切り出し、ピクセル単位の集約）
  gui.py      Tkinter の画面
tests/        pytest による単体テスト（GUI 以外）
```

## テスト

```bash
pip install pytest
python -m pytest tests
```
