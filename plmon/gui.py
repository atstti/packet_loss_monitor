"""Tkinter GUI。測定は plmon.core のワーカースレッドが行い、UI は 500ms ごとに統計を読むだけ。"""

import os
import queue
import subprocess
import threading
import time
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, alerts, config, core
from .csvlog import DailyCsvLogger, default_log_dir, export_csv
from .graph import (build_series, count_ticks, format_tick, format_time_tick, nice_ticks,
                    select_history, time_ticks)

COLORS = {
    "bg": "#f6f7f9",
    "panel": "#ffffff",
    "line": "#2563eb",
    "grid": "#e5e7eb",
    "loss": "#dc2626",
    "text": "#111827",
    "sub": "#6b7280",
    "ok": "#16a34a",
    "warn": "#d97706",
    "alert_bg": "#fee2e2",
}
TICK_MS = 500
# 重ね表示の系列色（赤はロス表示専用なので使わない）
SERIES_COLORS = ("#2563eb", "#ea580c", "#059669", "#9333ea", "#0891b2", "#ca8a04",
                 "#db2777", "#4b5563")


class App:
    def __init__(self, root, config_path=None):
        self.root = root
        root.title(f"Packet Loss Monitor {__version__}")
        root.geometry("1080x720")
        root.minsize(900, 600)
        root.configure(bg=COLORS["bg"])

        self.config_path = config_path or config.default_config_path()
        self.targets = []
        self.running = False
        self._after_ids = {}
        self._ui_queue = queue.Queue()  # ワーカースレッド -> UI スレッドへの依頼
        self.alerts = alerts.AlertMonitor()
        self.logger = None  # DailyCsvLogger（自動ログ有効時）
        self.history_win = None
        self._loading = False  # 設定反映中は自動保存しない
        self.graph_unit = "count"
        self.graph_span = tk.IntVar(value=120)
        self.hidden_ids = set()  # 重ね表示で非表示にしたターゲット

        self._set_window_icon()
        self._build_ui()
        self._load_startup_config()
        self._refresh()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(TICK_MS, self._tick)

    # ---- UI構築 ----
    def _set_window_icon(self):
        """ウィンドウ / タスクバー / Dock のアイコン（無くても起動には影響しない）。"""
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png")
        try:
            self._icon = tk.PhotoImage(file=path)  # 参照を保持しないと消える
            self.root.iconphoto(True, self._icon)
        except (tk.TclError, OSError):
            self._icon = None

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        filem = tk.Menu(menubar, tearoff=False)
        filem.add_command(label="設定をエクスポート…", command=self.export_config)
        filem.add_command(label="設定をインポート…", command=self.import_config)
        filem.add_separator()
        filem.add_command(label="測定データをCSV保存…", command=self.save_csv)
        filem.add_separator()
        filem.add_command(label="終了", command=self._on_close)
        menubar.add_cascade(label="ファイル", menu=filem)
        optm = tk.Menu(menubar, tearoff=False)
        self.autostart_var = tk.BooleanVar(value=False)
        optm.add_checkbutton(label="起動時に測定を自動開始", variable=self.autostart_var,
                             command=self._schedule_autosave)
        optm.add_command(label="設定ファイルの場所を開く", command=self.open_config_dir)
        menubar.add_cascade(label="設定", menu=optm)
        self.root.config(menu=menubar)

    def _build_ui(self):
        style = ttk.Style()
        style.configure("Treeview", rowheight=26)
        self._build_menu()

        # 1行目: ターゲットの追加（Mac は部品が大きいので、1行に詰め込みすぎない）
        top = ttk.Frame(self.root, padding=(10, 10, 10, 4))
        top.pack(fill="x")
        ttk.Label(top, text="ターゲット").pack(side="left")
        self.host_var = tk.StringVar()
        entry = ttk.Entry(top, textvariable=self.host_var, width=22)
        entry.pack(side="left", padx=(4, 6))
        entry.bind("<Return>", lambda e: self.add_target())
        self.mode_var = tk.StringVar(value="ICMP")
        ttk.Combobox(top, textvariable=self.mode_var, values=core.MODES,
                     width=6, state="readonly").pack(side="left")
        ttk.Label(top, text="ポート").pack(side="left", padx=(10, 2))
        self.port_var = tk.StringVar(value="443")
        ttk.Entry(top, textvariable=self.port_var, width=6).pack(side="left")
        ttk.Button(top, text="追加", width=6, command=self.add_target).pack(side="left", padx=(10, 0))

        # 1行目(続き): 間隔・タイムアウト（追加時の値 / 選択中ターゲットの変更）
        conf = ttk.Frame(self.root, padding=(10, 0, 10, 6))
        conf.pack(fill="x")
        ttk.Label(conf, text="間隔(秒)").pack(side="left")
        self.interval_var = tk.StringVar(value="1.0")
        ttk.Spinbox(conf, from_=0.2, to=3600, increment=0.1, textvariable=self.interval_var,
                    width=5).pack(side="left", padx=(4, 0))
        ttk.Label(conf, text="タイムアウト(ms)").pack(side="left", padx=(10, 2))
        self.timeout_var = tk.StringVar(value="1000")
        ttk.Spinbox(conf, from_=100, to=10000, increment=100, textvariable=self.timeout_var,
                    width=6).pack(side="left")
        ttk.Button(conf, text="選択に適用", width=10, command=self.apply_to_selected).pack(side="left", padx=(10, 0))
        ttk.Label(conf, text="← 一覧で選んだターゲットの間隔・タイムアウトを変更",
                  foreground=COLORS["sub"]).pack(side="left", padx=6)

        # 2行目: 集計とアラート
        opt = ttk.Frame(self.root, padding=(10, 0, 10, 6))
        opt.pack(fill="x")
        ttk.Label(opt, text="直近N回").pack(side="left")
        self.window_var = tk.StringVar(value="100")
        ttk.Spinbox(opt, from_=10, to=5000, increment=10, textvariable=self.window_var,
                    width=6).pack(side="left", padx=4)
        ttk.Separator(opt, orient="vertical").pack(side="left", fill="y", padx=10)
        ttk.Label(opt, text="アラート: 直近損失率").pack(side="left")
        self.threshold_var = tk.StringVar(value="5")
        ttk.Spinbox(opt, from_=0.1, to=100, increment=1, textvariable=self.threshold_var,
                    width=5).pack(side="left", padx=2)
        ttk.Label(opt, text="% 以上").pack(side="left")
        self.notify_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt, text="デスクトップ通知", variable=self.notify_var).pack(side="left", padx=(8, 0))
        self.sound_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt, text="音", variable=self.sound_var).pack(side="left", padx=(4, 0))
        self.history_btn = ttk.Button(opt, text="アラート履歴", command=self.show_alert_history)
        self.history_btn.pack(side="left", padx=6)
        self.window_var.trace_add("write", lambda *a: self._apply_window())

        # 3行目: 自動ログ
        logf = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        logf.pack(fill="x")
        ttk.Label(logf, text="自動ログ").pack(side="left", padx=(0, 8))
        self.log_enabled_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(logf, text="日付ごとにCSV保存", variable=self.log_enabled_var,
                        command=self._apply_logging).pack(side="left")
        self.log_dir_var = tk.StringVar(value=default_log_dir())
        # 右側の部品を先に右詰めで配置し、保存先欄は残りの幅に合わせて伸び縮みさせる
        ttk.Label(logf, text="(0=無期限)", foreground=COLORS["sub"]).pack(side="right", padx=2)
        self.retention_var = tk.StringVar(value="0")
        ttk.Spinbox(logf, from_=0, to=3650, increment=1, textvariable=self.retention_var,
                    width=5).pack(side="right")
        ttk.Label(logf, text="保持日数").pack(side="right", padx=(8, 2))
        ttk.Button(logf, text="フォルダを開く", command=self.open_log_dir).pack(side="right", padx=4)
        ttk.Button(logf, text="参照…", command=self.choose_log_dir).pack(side="right")
        ttk.Entry(logf, textvariable=self.log_dir_var, width=10,
                  state="readonly").pack(side="left", fill="x", expand=True, padx=6)
        self.retention_var.trace_add("write", lambda *a: self._apply_retention())

        # 設定変更は自動保存
        for var in (self.window_var, self.threshold_var, self.notify_var, self.sound_var,
                    self.retention_var, self.log_enabled_var, self.log_dir_var):
            var.trace_add("write", lambda *a: self._schedule_autosave())

        # 4行目: 測定操作
        ctrl = ttk.Frame(self.root, padding=(10, 0))
        ctrl.pack(fill="x")
        self.start_btn = ttk.Button(ctrl, text="▶ 測定開始", command=self.toggle)
        self.start_btn.pack(side="left")
        ttk.Button(ctrl, text="統計リセット", command=self.reset_stats).pack(side="left", padx=6)
        ttk.Button(ctrl, text="CSV保存", command=self.save_csv).pack(side="left")
        ttk.Separator(ctrl, orient="vertical").pack(side="left", fill="y", padx=10)
        ttk.Button(ctrl, text="選択したターゲットを削除", command=self.remove_target).pack(side="left")
        ttk.Label(ctrl, text="（Delete キー / 右クリックでも可）",
                  foreground=COLORS["sub"]).pack(side="left", padx=6)

        # ステータスバー（ウィンドウ最下部）
        sbar = ttk.Frame(self.root, padding=(10, 2))
        sbar.pack(side="bottom", fill="x")
        self.status_var = tk.StringVar(value="停止中")
        ttk.Label(sbar, textvariable=self.status_var, foreground=COLORS["sub"]).pack(side="left")
        self.log_status_var = tk.StringVar()
        self.log_status_label = ttk.Label(sbar, textvariable=self.log_status_var,
                                          foreground=COLORS["sub"])
        self.log_status_label.pack(side="right")

        cols = ("target", "mode", "conf", "state", "sent", "lost", "loss", "recent", "last",
                "avg", "minmax", "jitter", "burst")
        heads = ("ターゲット", "方式", "間隔 / タイムアウト", "状態", "送信", "損失", "損失率",
                 "直近損失率", "最新(ms)", "平均(ms)", "最小/最大", "ジッター", "最大連続")
        widths = (160, 50, 140, 50, 55, 50, 65, 80, 65, 65, 95, 60, 65)
        self.tree = ttk.Treeview(self.root, columns=cols, show="headings", height=6,
                                 selectmode="browse")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w" if c == "target" else "center")
        self.tree.tag_configure("bad", foreground=COLORS["loss"])
        self.tree.tag_configure("warn", foreground=COLORS["warn"])
        self.tree.tag_configure("alert", foreground=COLORS["loss"], background=COLORS["alert_bg"])

        # アラート中だけ表示するバナー
        self.banner = tk.Frame(self.root, bg=COLORS["alert_bg"], highlightthickness=1,
                               highlightbackground=COLORS["loss"])
        self.banner_var = tk.StringVar()
        tk.Label(self.banner, textvariable=self.banner_var, bg=COLORS["alert_bg"],
                 fg=COLORS["loss"], anchor="w", justify="left",
                 font=("TkDefaultFont", 10, "bold")).pack(side="left", fill="x", expand=True,
                                                          padx=8, pady=4)
        self.tree.pack(fill="x", padx=10, pady=10)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._on_select())
        self.tree.bind("<Delete>", lambda e: self.remove_target())
        self.tree.bind("<BackSpace>", lambda e: self.remove_target())  # Mac の delete キー
        self.row_menu = tk.Menu(self.root, tearoff=False)
        self.row_menu.add_command(label="このターゲットを削除", command=self.remove_target)
        # 右クリック: Windows/Linux は Button-3、Mac は Button-2 か Control+クリック
        for seq in ("<Button-3>", "<Button-2>", "<Control-Button-1>"):
            self.tree.bind(seq, self._on_row_context_menu)

        gbar = ttk.Frame(self.root, padding=(10, 0))
        gbar.pack(fill="x")
        self.graph_title = tk.StringVar(value="（ターゲットを選択するとグラフが表示されます）")
        ttk.Label(gbar, textvariable=self.graph_title).pack(side="left")
        # 重ね表示 / 表示範囲: [直近N回 | 直近N分] + 範囲
        self.span_text_var = tk.StringVar()
        self.span_cb = ttk.Combobox(gbar, textvariable=self.span_text_var, width=7,
                                    state="readonly")
        self.span_cb.pack(side="right")
        self.span_cb.bind("<<ComboboxSelected>>", lambda e: self._on_span_selected())
        self.unit_var = tk.StringVar(value="count")
        ttk.Radiobutton(gbar, text="時間", value="minutes", variable=self.unit_var,
                        command=self._on_unit_changed).pack(side="right", padx=(0, 6))
        ttk.Radiobutton(gbar, text="回数", value="count", variable=self.unit_var,
                        command=self._on_unit_changed).pack(side="right")
        ttk.Label(gbar, text="表示範囲:").pack(side="right", padx=(0, 4))
        self.overlay_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(gbar, text="全ターゲットを重ねる", variable=self.overlay_var,
                        command=self._on_graph_option).pack(side="right", padx=(0, 14))
        self._sync_span_widgets()

        self.canvas = tk.Canvas(self.root, bg=COLORS["panel"], highlightthickness=1,
                                highlightbackground=COLORS["grid"])
        self.canvas.pack(fill="both", expand=True, padx=10, pady=(4, 4))
        self.canvas.bind("<Configure>", lambda e: self._draw_graph())

    # ---- 入力値 ----
    @staticmethod
    def _num(var, default, lo, hi, cast=float):
        try:
            v = float(var.get())
            if v != v or v in (float("inf"), float("-inf")):
                return default
            return cast(max(lo, min(hi, v)))
        except (ValueError, TypeError, tk.TclError):
            return default

    def _interval(self):
        return self._num(self.interval_var, 1.0, core.MIN_INTERVAL, core.MAX_INTERVAL)

    def _timeout(self):
        return self._num(self.timeout_var, 1000, core.MIN_TIMEOUT, core.MAX_TIMEOUT, int)

    def _window(self):
        return self._num(self.window_var, 100, 10, 5000, int)

    def _threshold(self):
        return self._num(self.threshold_var, 5.0, 0.1, 100.0)

    def _retention(self):
        return self._num(self.retention_var, 0, 0, 3650, int)

    def _debounce(self, key, func, ms=600):
        """入力が止まってから1回だけ実行する。"""
        if key in self._after_ids:
            self.root.after_cancel(self._after_ids[key])
        self._after_ids[key] = self.root.after(ms, func)

    def _apply_window(self):
        for t in self.targets:
            t.stats.set_window(self._window())

    # ---- ターゲット操作 ----
    def _add_target_obj(self, host, mode, port, interval, timeout_ms):
        t = core.Target(host, mode, port, interval, timeout_ms, self._window())
        self.targets.append(t)
        self.tree.insert("", "end", iid=t.id, values=(t.label, t.mode, self._conf_text(t)))
        if self.running:
            t.start(self._on_result)
        return t

    @staticmethod
    def _conf_text(t):
        return f"{t.interval:g}秒 / {t.timeout_ms}ms"

    def add_target(self):
        try:
            mode = self.mode_var.get()
            port = core.parse_port(self.port_var.get())
            host, port = core.parse_target(self.host_var.get(), mode, port)
        except ValueError as e:
            messagebox.showerror("入力エラー", str(e))
            return
        if any(t.same_endpoint(host, mode, port) for t in self.targets):
            messagebox.showinfo("重複", "同じターゲットが既に登録されています")
            return
        t = self._add_target_obj(host, mode, port, self._interval(), self._timeout())
        self.host_var.set("")
        self.tree.selection_set(t.id)
        self._schedule_autosave()

    def apply_to_selected(self):
        """選択中ターゲットの間隔・タイムアウトを変更（測定中ならすぐ反映）。"""
        t = self._selected_target(fallback=False)
        if t is None:
            messagebox.showinfo("未選択", "一覧で変更するターゲットを選択してください")
            return
        t.update_settings(self._interval(), self._timeout())
        self.tree.set(t.id, "conf", self._conf_text(t))
        self.status_var.set(f"{t.label} の設定を変更しました（{self._conf_text(t)}）")
        self._schedule_autosave()

    def _on_select(self):
        t = self._selected_target(fallback=False)
        if t is not None:  # 選択したターゲットの設定を入力欄へ（「選択に適用」で編集できる）
            self.interval_var.set(f"{t.interval:g}")
            self.timeout_var.set(str(t.timeout_ms))
        self._draw_graph()

    def _on_row_context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        self.tree.focus(row)
        try:
            self.row_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.row_menu.grab_release()
        return "break"

    def _target_by_id(self, tid):
        return next((t for t in self.targets if t.id == tid), None)

    def _remove(self, t):
        t.stop()
        self.targets.remove(t)
        self.alerts.forget(t.id)
        self.hidden_ids.discard(t.id)
        if self.tree.exists(t.id):
            self.tree.delete(t.id)

    def remove_target(self):
        t = self._selected_target(fallback=False)
        if t is None:
            return
        self._remove(t)
        self._update_banner()
        self._draw_graph()
        self._schedule_autosave()

    # ---- 設定の保存・復元 ----
    def _collect_config(self):
        return {
            "targets": [config.target_to_dict(t) for t in self.targets],
            "window": self._window(),
            "autostart": self.autostart_var.get(),
            "alert": {"threshold": self._threshold(), "notify": self.notify_var.get(),
                      "sound": self.sound_var.get()},
            "log": {"enabled": self.log_enabled_var.get(), "dir": self.log_dir_var.get(),
                    "retention_days": self._retention()},
            "graph": {"unit": self.graph_unit, "span": self.graph_span.get(),
                      "overlay": self.overlay_var.get()},
        }

    def _apply_config(self, cfg):
        """検証済みの設定を画面とターゲットに反映する。測定中なら新しい構成で継続。"""
        self._loading = True
        try:
            was_running = self.running
            if was_running:
                self.toggle()
            for t in list(self.targets):
                self._remove(t)
            self.window_var.set(str(cfg["window"]))
            self.autostart_var.set(cfg["autostart"])
            self.threshold_var.set(f"{cfg['alert']['threshold']:g}")
            self.notify_var.set(cfg["alert"]["notify"])
            self.sound_var.set(cfg["alert"]["sound"])
            self.log_dir_var.set(cfg["log"]["dir"])
            self.retention_var.set(str(cfg["log"]["retention_days"]))
            self.log_enabled_var.set(cfg["log"]["enabled"])
            self.graph_unit = cfg["graph"]["unit"]
            self.graph_span.set(cfg["graph"]["span"])
            self._sync_span_widgets()
            self.overlay_var.set(cfg["graph"]["overlay"])
            self.hidden_ids.clear()
            for td in cfg["targets"]:
                self._add_target_obj(td["host"], td["mode"], td["port"], td["interval"],
                                     td["timeout_ms"])
            self._apply_logging()
            self._update_banner()
            if was_running and self.targets:
                self.toggle()
        finally:
            self._loading = False
        self._refresh()
        self._draw_graph()

    def _load_startup_config(self):
        path = self.config_path
        try:
            cfg, warnings = config.load(path)
        except (ValueError, OSError) as e:
            # 壊れた設定は退避して既定値で起動（上書きで失わないように）
            backup = path + ".broken"
            try:
                os.replace(path, backup)
            except OSError:
                backup = None
            cfg, warnings = config.defaults(), [
                f"設定ファイルを読み込めませんでした: {e}",
                f"既定の設定で起動します。元のファイル: {backup}" if backup else "既定の設定で起動します。"]
        self._apply_config(cfg)
        if warnings:
            self.root.after(300, lambda: messagebox.showwarning("設定の読み込み", "\n".join(warnings)))
        if cfg["autostart"] and self.targets:
            self.root.after(500, lambda: None if self.running else self.toggle())

    def _schedule_autosave(self):
        if not self._loading:
            self._debounce("autosave", self._autosave, 1000)

    def _autosave(self):
        try:
            config.save(self.config_path, self._collect_config())
        except OSError as e:
            self.status_var.set(f"設定を保存できませんでした: {e}")

    def export_config(self):
        path = filedialog.asksaveasfilename(
            title="設定をエクスポート", defaultextension=".json",
            initialfile="packet_loss_monitor_settings.json",
            filetypes=[("JSON", "*.json"), ("すべて", "*.*")])
        if not path:
            return
        try:
            config.save(path, self._collect_config())
            self.status_var.set(f"設定をエクスポートしました: {os.path.basename(path)}")
        except OSError as e:
            messagebox.showerror("保存エラー", str(e))

    def import_config(self):
        path = filedialog.askopenfilename(title="設定をインポート",
                                          filetypes=[("JSON", "*.json"), ("すべて", "*.*")])
        if not path:
            return
        try:
            cfg, warnings = config.load(path)
        except (ValueError, OSError) as e:
            messagebox.showerror("読み込みエラー", str(e))
            return
        self._apply_config(cfg)
        self._autosave()
        msg = f"{len(cfg['targets'])}件のターゲットを読み込みました"
        self.status_var.set(msg)
        if warnings:
            messagebox.showwarning("設定の読み込み", msg + "\n\n" + "\n".join(warnings))

    def open_config_dir(self):
        self._open_folder(os.path.dirname(self.config_path))

    # ---- グラフの表示範囲 ----
    @staticmethod
    def _span_label(unit, n):
        return f"{n}回" if unit == "count" else f"{n}分"

    def _sync_span_widgets(self):
        unit = self.graph_unit
        choices = config.SPAN_CHOICES[unit]
        if self.graph_span.get() not in choices:
            self.graph_span.set(choices[1])
        self.unit_var.set(unit)
        self.span_cb.config(values=[self._span_label(unit, n) for n in choices])
        self.span_text_var.set(self._span_label(unit, self.graph_span.get()))

    def _on_unit_changed(self):
        self.graph_unit = self.unit_var.get()
        self._sync_span_widgets()
        self._on_graph_option()

    def _on_span_selected(self):
        idx = self.span_cb.current()
        if idx >= 0:
            self.graph_span.set(config.SPAN_CHOICES[self.graph_unit][idx])
        self._on_graph_option()

    def _on_graph_option(self):
        self._draw_graph()
        self._schedule_autosave()

    # ---- 測定制御 ----
    def toggle(self):
        if self.running:
            for t in self.targets:
                t.stop()
            self.running = False
            self.alerts.clear()
            self._update_banner()
            self.start_btn.config(text="▶ 測定開始")
            self.status_var.set("停止中")
        else:
            if not self.targets:
                messagebox.showinfo("ターゲットなし", "測定対象を追加してください")
                return
            for t in self.targets:
                t.start(self._on_result)
            self.running = True
            self.start_btn.config(text="■ 停止")
            self.status_var.set("測定中…")

    def reset_stats(self):
        for t in self.targets:
            t.stats.reset()
        self.alerts.clear()
        self._update_banner()
        self._refresh()
        self._draw_graph()

    def save_csv(self):
        if not any(t.stats.sent for t in self.targets):
            messagebox.showinfo("データなし", "保存できる測定データがありません")
            return
        default = datetime.now().strftime("packet_loss_%Y%m%d_%H%M%S.csv")
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=default,
                                            filetypes=[("CSV", "*.csv")])
        if not path:
            return
        targets = list(self.targets)
        self.status_var.set("保存中…")

        def work():  # 大量データの書き出しで UI を止めない
            try:
                n = export_csv(path, targets)
                msg, err = f"保存しました: {os.path.basename(path)}（{n}件）", None
            except OSError as e:
                msg, err = "保存に失敗しました", str(e)
            self._ui_queue.put(lambda: self._save_done(msg, err))

        threading.Thread(target=work, daemon=True).start()

    def _save_done(self, msg, err):
        self.status_var.set(msg)
        if err:
            messagebox.showerror("保存エラー", err)

    # ---- 自動ログ ----
    def _on_result(self, target, ts, res):
        """ワーカースレッドから呼ばれる。キューに積むだけ。"""
        lg = self.logger
        if lg is not None:
            lg.log_sample(ts, target.label, target.mode, res.rtt, res.error)

    def _apply_logging(self):
        old = self.logger
        if self.log_enabled_var.get():
            if old is not None and old.directory == self.log_dir_var.get():
                return
            lg = DailyCsvLogger(self.log_dir_var.get(), retention_days=self._retention())
            lg.start()
            self.logger = lg
        else:
            self.logger = None
        if old is not None:  # 残りの書き出しを待つので UI スレッドでは join しない
            threading.Thread(target=old.stop, daemon=True).start()
        self._update_log_status()

    def _apply_retention(self):
        if self.logger is not None:
            self.logger.retention_days = self._retention()

    def choose_log_dir(self):
        path = filedialog.askdirectory(initialdir=self.log_dir_var.get(), mustexist=False,
                                       title="ログの保存先フォルダ")
        if path:
            self.log_dir_var.set(os.path.normpath(path))
            if self.log_enabled_var.get():
                self._apply_logging()

    def open_log_dir(self):
        self._open_folder(self.log_dir_var.get())

    def _open_folder(self, path):
        try:
            os.makedirs(path, exist_ok=True)
            if core.IS_WINDOWS:
                os.startfile(path)  # noqa: S606 (フォルダを開くだけ)
            else:
                subprocess.Popen(["open" if core.IS_MAC else "xdg-open", path],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            messagebox.showerror("フォルダを開けません", str(e))

    def _update_log_status(self):
        lg = self.logger
        if lg is None:
            self.log_status_var.set("自動ログ: オフ")
            self.log_status_label.config(foreground=COLORS["sub"])
        elif lg.last_error:
            self.log_status_var.set(f"ログ書き込みエラー: {lg.last_error}")
            self.log_status_label.config(foreground=COLORS["loss"])
        else:
            name = os.path.basename(lg.current_path) if lg.current_path else "（待機中）"
            extra = f"  欠落 {lg.dropped}件" if lg.dropped else ""
            self.log_status_var.set(f"自動ログ: {name}  {lg.rows_written}行{extra}")
            self.log_status_label.config(foreground=COLORS["warn"] if lg.dropped else COLORS["sub"])

    # ---- 表示更新 ----
    def _tick(self):
        self._drain_ui_queue()
        snaps = self._refresh()
        self._check_alerts(snaps)
        self._update_log_status()
        self._draw_graph()
        self.root.after(TICK_MS, self._tick)

    def _drain_ui_queue(self):
        while True:
            try:
                func = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            func()

    # ---- アラート ----
    def _check_alerts(self, snaps):
        self.alerts.threshold = self._threshold()
        self.alerts.min_samples = min(10, self._window())
        if not self.running:
            return
        for t in self.targets:
            ev = self.alerts.evaluate(t.id, t.label, snaps[t.id])
            if ev:
                self._on_alert_event(ev)
        self._update_banner(snaps)

    def _on_alert_event(self, ev):
        title, msg = alerts.describe(ev)
        if self.logger is not None:
            self.logger.log_alert(ev.ts, ev.label, ev.kind, ev.loss, ev.threshold)
        self.status_var.set(f"{datetime.fromtimestamp(ev.ts):%H:%M:%S} {title}")
        if ev.kind == alerts.RAISED and self.sound_var.get():
            self.root.bell()
        if self.notify_var.get():
            def done(ok):
                if not ok:
                    self._ui_queue.put(lambda: self.status_var.set(
                        "デスクトップ通知を送れませんでした（画面上のアラートは有効です）"))
            alerts.send_notification(title, msg, on_done=done)
        self._refresh_history_window()

    def _update_banner(self, snaps=None):
        active = [t for t in self.targets if t.id in self.alerts.active]
        self.history_btn.config(text=f"アラート履歴 ({len(self.alerts.history)})")
        if not active:
            self.banner.pack_forget()
            return
        parts = []
        for t in active:
            loss = snaps[t.id]["recent_loss"] if snaps else self.alerts.active[t.id].loss
            since = datetime.fromtimestamp(self.alerts.active[t.id].ts).strftime("%H:%M:%S")
            parts.append(f"{t.label} {loss:.1f}%（{since}〜）")
        self.banner_var.set(f"⚠ パケットロス警告（しきい値 {self._threshold():g}%）:  " + "  /  ".join(parts))
        if not self.banner.winfo_ismapped():
            self.banner.pack(fill="x", padx=10, pady=(8, 0), before=self.tree)

    def show_alert_history(self):
        if self.history_win and self.history_win.winfo_exists():
            self.history_win.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("アラート履歴")
        win.geometry("620x320")
        cols = ("time", "kind", "target", "loss", "threshold")
        tv = ttk.Treeview(win, columns=cols, show="headings")
        for c, h, w in zip(cols, ("時刻", "種別", "ターゲット", "直近損失率", "しきい値"),
                           (150, 60, 200, 90, 80)):
            tv.heading(c, text=h)
            tv.column(c, width=w, anchor="w" if c == "target" else "center")
        tv.tag_configure(alerts.RAISED, foreground=COLORS["loss"])
        tv.tag_configure(alerts.CLEARED, foreground=COLORS["ok"])
        sb = ttk.Scrollbar(win, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb.pack(side="left", fill="y", pady=8, padx=(0, 8))
        self.history_win, self.history_tree = win, tv
        self._refresh_history_window()

    def _refresh_history_window(self):
        if not (self.history_win and self.history_win.winfo_exists()):
            return
        tv = self.history_tree
        tv.delete(*tv.get_children())
        for ev in reversed(self.alerts.history):  # 新しい順
            tv.insert("", "end", tags=(ev.kind,), values=(
                datetime.fromtimestamp(ev.ts).strftime("%Y-%m-%d %H:%M:%S"),
                "発生" if ev.kind == alerts.RAISED else "復旧",
                ev.label, f"{ev.loss:.1f}%", f"{ev.threshold:g}%"))

    def _refresh(self):
        f = lambda v: "-" if v is None else f"{v:.1f}"
        snaps = {}
        threshold = self._threshold()
        for t in self.targets:
            s = snaps[t.id] = t.stats.snapshot()
            state = {None: "-", True: "OK", False: "LOSS"}[s["last_ok"]]
            tag = ()
            if t.id in self.alerts.active:
                tag = ("alert",)
            elif s["recent_loss"] >= threshold:
                tag = ("bad",)
            elif s["recent_loss"] > 0:
                tag = ("warn",)
            if self.tree.exists(t.id):
                self.tree.item(t.id, tags=tag, values=(
                    t.label, t.mode, self._conf_text(t), state, s["sent"], s["lost"],
                    f"{s['loss']:.1f}%", f"{s['recent_loss']:.1f}%",
                    f(s["last"]), f(s["avg"]),
                    f"{f(s['min'])} / {f(s['max'])}", f(s["jitter"]), s["max_burst"],
                ))
        return snaps

    def _selected_target(self, fallback=True):
        sel = self.tree.selection()
        if not sel:
            return self.targets[0] if (fallback and self.targets) else None
        return self._target_by_id(sel[0])

    def _margin(self):
        """left, right, top, bottom。重ね表示では右側を凡例に使う。"""
        return (56, 210 if self.overlay_var.get() else 15, 20, 26)

    def _color_of(self, t):
        return SERIES_COLORS[self.targets.index(t) % len(SERIES_COLORS)]

    def _draw_graph(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 100 or h < 80:
            return
        t = self._selected_target()
        if t is None:
            self.graph_title.set("（ターゲットを追加してください）")
            return
        if self.overlay_var.get():
            self._draw_overlay(c, w, h)
            return
        unit, span, now = self.graph_unit, self.graph_span.get(), time.time()
        ml, mr, mt, mb = self._margin()
        pw, ph = w - ml - mr, h - mt - mb

        data = select_history(t.stats, unit, span, now)
        ser = build_series(data, unit, span, pw, now, gap_s=self._gap_seconds(t))
        lost = sum(1 for _, r in data if r is None)
        view_loss = f"{lost / len(data) * 100:.1f}%" if data else "-"
        self.graph_title.set(f"{t.label}  レイテンシ推移（赤線＝パケットロス）  "
                             f"表示範囲 {len(data)}回中 ロス {lost}回 ({view_loss})")

        ymax, ystep = nice_ticks(ser.vmax * 1.1 if ser.vmax else 10)
        self._draw_axes(c, w, ymax, ystep, unit, span, now)
        loss_w = 1 if len(data) > pw else 2  # 1列に複数サンプルを集約しているときは細線
        for x in ser.losses:
            X = ml + x * pw
            c.create_line(X, mt, X, mt + ph, fill=COLORS["loss"], width=loss_w)
        self._draw_segments(c, ser.segments, ymax, COLORS["line"])

    def _draw_overlay(self, c, w, h):
        """全ターゲットを1枚に重ねる。ロスは上部のレーンにターゲット色で表示。"""
        unit, span, now = self.graph_unit, self.graph_span.get(), time.time()
        ml, mr, mt, mb = self._margin()
        pw, ph = w - ml - mr, h - mt - mb
        selected = self._selected_target(fallback=False)
        shown = [t for t in self.targets if t.id not in self.hidden_ids]

        rows = []  # (target, series, 表示範囲の件数, ロス数, 平均)
        for t in self.targets:
            data = select_history(t.stats, unit, span, now)
            ser = build_series(data, unit, span, pw, now, gap_s=self._gap_seconds(t))
            rtts = [r for _, r in data if r is not None]
            rows.append((t, ser, len(data), len(data) - len(rtts),
                         sum(rtts) / len(rtts) if rtts else None))

        # ロス用レーンの分だけ上を空ける
        lane_h = 6
        band = lane_h * len(shown) + 4 if shown else 0
        vmax = max((ser.vmax for t, ser, *_ in rows if t in shown and ser.vmax), default=None)
        usable = max(0.3, (ph - band) / ph)
        ymax, ystep = nice_ticks((vmax * 1.05 if vmax else 10) / usable)
        self._draw_axes(c, w, ymax, ystep, unit, span, now)

        for lane, t in enumerate(shown):
            ser = next(r[1] for r in rows if r[0] is t)
            color = self._color_of(t)
            y0 = mt + 2 + lane * lane_h
            for x in ser.losses:
                X = ml + x * pw
                c.create_rectangle(X - 1, y0, X + 1, y0 + lane_h - 2, fill=color, outline="")
        if shown:
            c.create_line(ml, mt + band, w - mr, mt + band, fill=COLORS["grid"], dash=(1, 3))
        # 選択中のターゲットを最後に太く描いて前面に
        for t in sorted(shown, key=lambda x: x is selected):
            ser = next(r[1] for r in rows if r[0] is t)
            self._draw_segments(c, ser.segments, ymax, self._color_of(t),
                                width=3 if t is selected else 1.5)

        # 凡例（クリックで表示/非表示）
        lx, ly = w - mr + 12, mt
        c.create_text(lx, ly, text="凡例（クリックで表示切替）", anchor="nw",
                      fill=COLORS["sub"], font=("TkDefaultFont", 8))
        ly += 18
        for t, ser, n, lost, avg in rows:
            hidden = t.id in self.hidden_ids
            color = "#d1d5db" if hidden else self._color_of(t)
            tag = f"legend-{t.id}"
            # 行全体をクリック可能にする背景（塗りが無いと Tk は輪郭しか反応しない）
            c.create_rectangle(lx - 4, ly - 2, w - 4, ly + 32, outline="", fill=COLORS["panel"],
                               tags=(tag,))
            c.create_rectangle(lx, ly + 3, lx + 14, ly + 11, fill=color, outline="", tags=(tag,))
            name = t.label if len(t.label) <= 22 else t.label[:21] + "…"
            c.create_text(lx + 20, ly, text=name, anchor="nw", tags=(tag,),
                          fill=COLORS["sub"] if hidden else COLORS["text"],
                          font=("TkDefaultFont", 9, "bold" if t is selected else "normal"))
            loss = f"{lost / n * 100:.1f}%" if n else "-"
            avg_s = f"{avg:.1f}ms" if avg is not None else "-"
            small = ("TkDefaultFont", 8)
            loss_item = c.create_text(lx + 20, ly + 16, text=f"ロス {loss}", anchor="nw", tags=(tag,),
                                      fill=COLORS["loss"] if lost and not hidden else COLORS["sub"],
                                      font=small)
            c.create_text(c.bbox(loss_item)[2] + 8, ly + 16, text=f"平均 {avg_s}", anchor="nw",
                          tags=(tag,), fill=COLORS["sub"], font=small)
            c.tag_bind(tag, "<Button-1>", lambda e, tid=t.id: self._toggle_series(tid))
            ly += 38

        title = "全ターゲット比較  上部の帯＝各ターゲットのロス"
        if unit == "count" and len({t.interval for t in shown}) > 1:
            title += "  ※間隔が異なるため「時間」表示がおすすめです"
        self.graph_title.set(title)

    def _toggle_series(self, tid):
        if tid in self.hidden_ids:
            self.hidden_ids.discard(tid)
        else:
            self.hidden_ids.add(tid)
        self._draw_graph()

    @staticmethod
    def _gap_seconds(t):
        """これ以上データが空いたら測定停止とみなして線を切る。"""
        return max(3 * t.interval, t.interval + t.timeout_ms / 1000 + 2)

    def _draw_segments(self, c, segments, ymax, color, width=2):
        ml, mr, mt, mb = self._margin()
        pw = c.winfo_width() - ml - mr
        ph = c.winfo_height() - mt - mb
        for seg in segments:
            pts = [(ml + x * pw, mt + ph * (1 - min(r, ymax) / ymax)) for x, r in seg]
            if len(pts) >= 2:
                c.create_line(*[v for p in pts for v in p], fill=color, width=width)
            else:  # 前後がロスの孤立点
                x, y = pts[0]
                c.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="")

    def _draw_axes(self, c, w, ymax, ystep, unit, span, now):
        ml, mr, mt, mb = self._margin()
        h = c.winfo_height()
        pw, ph = w - ml - mr, h - mt - mb
        font = ("TkDefaultFont", 8)
        for i in range(int(round(ymax / ystep)) + 1):
            v = ystep * i
            y = mt + ph * (1 - v / ymax)
            c.create_line(ml, y, w - mr, y, fill=COLORS["grid"])
            c.create_text(ml - 6, y, text=format_tick(v, ystep), anchor="e",
                          fill=COLORS["sub"], font=font)
        c.create_text(ml + 4, 3, text="ms", anchor="nw", fill=COLORS["sub"], font=font)
        # X軸
        if unit == "minutes":
            t0 = now - span * 60
            ticks, step = time_ticks(t0, now)
            xticks = [((tt - t0) / (span * 60), format_time_tick(tt, step)) for tt in ticks]
        else:
            xticks = count_ticks(span)
        for x, label in xticks:
            X = ml + x * pw
            c.create_line(X, mt, X, mt + ph, fill=COLORS["grid"], dash=(2, 4))
            anchor = "ne" if x > 0.97 else ("nw" if x < 0.03 else "n")
            c.create_text(X, mt + ph + 4, text=label, anchor=anchor, fill=COLORS["sub"], font=font)

    def _on_close(self):
        self._autosave()
        for t in self.targets:
            t.stop()
        if self.logger is not None:
            self.logger.stop(timeout=2.0)  # 終了時だけは書き出しを待つ
        self.root.destroy()


def enable_windows_dpi_awareness():
    """高DPIの Windows で文字がぼやけないようにする。"""
    if core.IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def main():
    enable_windows_dpi_awareness()
    root = tk.Tk()
    App(root)
    root.mainloop()
