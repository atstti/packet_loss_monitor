#!/usr/bin/env python3
"""
Packet Loss Monitor - パケットロス測定デスクトップアプリ

標準ライブラリのみで動作します（Python 3.9+、Tkinter 同梱版）。

  python packet_loss_monitor.py

測定方式
  ICMP : OS標準の ping コマンドを1回ずつ実行（Windows / macOS / Linux 対応）
  TCP  : 指定ポートへの接続時間を測定（管理者権限不要、ICMPが遮断された環境向け）

ターゲット指定例
  8.8.8.8 / example.com / 2001:db8::1     -> ICMP / TCP
  example.com:443 / [2001:db8::1]:443     -> TCP（ポート指定は TCP のみ）
"""

from plmon.launcher import main

if __name__ == "__main__":
    main()
