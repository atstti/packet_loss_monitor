# Packet Loss Monitor

パケットロスとレイテンシを継続測定するデスクトップアプリです。Python 標準ライブラリ（Tkinter）だけで動きます。

- Python 3.9 以上（Windows / macOS は python.org のインストーラ版。Tkinter が同梱されています）
- Windows / macOS / Linux 対応。日本語版 Windows の ping 出力（cp932）にも対応

## インストール

### A. Windows 用 exe（Python 不要）
GitHub Actions がビルドした `PacketLossMonitor.exe` をダウンロードして、好きなフォルダに置いて実行します。インストーラは不要です。設定とログはユーザーフォルダに保存されます。

- 署名していない exe なので、初回は SmartScreen の警告が出ることがあります（「詳細情報」→「実行」）。
- 入手場所: GitHub の **Releases**。`plmon/__init__.py` の `__version__` を上げて `main` に push すると、Actions がそのバージョンの Release（例 `v1.0.1`）を自動で作り、exe と wheel を添付します。

### A'. Mac 用アプリ（Apple Silicon、Python 不要）
Releases の `PacketLossMonitor-macOS-AppleSilicon.zip` をダウンロードして展開し、`PacketLossMonitor.app` を「アプリケーション」フォルダに移します。

- Apple の署名・公証をしていないため、初回は「開けません」と表示されます。一度だけ次のどちらかで許可してください。
  - 「システム設定」→「プライバシーとセキュリティ」の下の方にある「このまま開く」を押す（macOS 15 以降はこの方法）
  - ターミナルで `xattr -dr com.apple.quarantine /Applications/PacketLossMonitor.app` を実行する
- Intel Mac では、下の B（pip）を使ってください。
- デスクトップ通知は初回に「通知を許可しますか」と聞かれることがあります（通知は「スクリプトエディタ」の名前で届きます）。

### B. pip でインストール（Python 3.9 以上）
```bash
pip install packet_loss_monitor-1.0.0-py3-none-any.whl
```
GitHub に置いた場合は、`pip install git+https://github.com/<ユーザー>/<リポジトリ>.git` でもインストールできます。

インストールすると `packet-loss-monitor` コマンドで起動できます（Windows ではコンソール窓は出ません。`Scripts\packet-loss-monitor.exe` へのショートカットをデスクトップに作ると便利です）。
アンインストールは `pip uninstall packet-loss-monitor` です。

### C. ソースから直接
```bash
python packet_loss_monitor.py
```

## ビルド

```bash
pip install build pyinstaller
python -m build                      # dist/ に .whl と .tar.gz
pyinstaller --onefile --windowed --name PacketLossMonitor --paths . packet_loss_monitor.py
```
exe は、ビルドしたのと同じ OS 向けにしか作れません（Windows 用 exe は Windows 上でビルドする）。`.github/workflows/build.yml` の流れ: Windows / Linux × Python 3.9 / 3.12 でテスト → Windows 上で exe と wheel をビルド → Release を作成（そのバージョンの Release が既にあれば、足りないファイルだけ追加）。Mac は別系統で、テストと .app のビルドを1つのジョブで行い、できたものを同じ Release に追加します。Mac 側が遅れても Windows 版の公開は止まりません。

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
packet_loss_monitor.py  起動スクリプト（ソースから直接起動する場合）
pyproject.toml          パッケージ定義（pip install / python -m build）
.github/workflows/      テストと Windows exe ビルドの CI
plmon/
  launcher.py エントリポイント（Python / Tkinter の確認）
  core.py     入力検証、ping / TCP 測定、統計 (Stats)、測定スレッド (Target)
  alerts.py   しきい値判定 (AlertMonitor)、デスクトップ通知
  csvlog.py   CSV 保存、日付ローテーションの自動ログ (DailyCsvLogger)
  config.py   設定 JSON の検証・保存・読み込み
  graph.py    グラフ用の計算（目盛り、表示範囲の切り出し、ピクセル単位の集約）
  gui.py      Tkinter の画面
tests/        pytest による単体テスト（GUI 以外）
assets/       アイコン（exe 用 .ico / Mac 用 .icns）。plmon/assets/icon.png はウィンドウ用
tools/make_icon.py  アイコン生成スクリプト（開発用、Pillow が必要）
```

## テスト

```bash
pip install pytest
python -m pytest tests
```
