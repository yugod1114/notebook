#!/usr/bin/env python3
"""
笔记本性能实时监测系统
功能：CPU/内存/磁盘/网络/电池/温度 实时监测 + 阈值告警
依赖：psutil (pip install psutil)
可选：win10toast (pip install win10toast) —— 更好的通知体验
"""

import tkinter as tk
from tkinter import ttk
import threading
import time
import os
import sys
import json
from collections import deque
from datetime import datetime

try:
    import psutil
except ImportError:
    print("请先安装 psutil: pip install psutil")
    sys.exit(1)


# ============================================================
# 配置管理
# ============================================================
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "monitor_config.json")

DEFAULT_CONFIG = {
    "thresholds": {
        "cpu": 90,
        "memory": 85,
        "disk": 90,
        "battery_low": 20,
        "temperature": 80,
    },
    "alerts": {
        "enabled": True,
        "cooldown_seconds": 30,
        "sound": False,
    },
    "monitor": {
        "interval_ms": 1000,
        "history_seconds": 120,
    }
}


def load_config():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        merged = DEFAULT_CONFIG.copy()
        for section in DEFAULT_CONFIG:
            if section in cfg:
                merged[section].update(cfg[section])
        return merged
    except (FileNotFoundError, json.JSONDecodeError):
        return DEFAULT_CONFIG.copy()


def save_config(cfg):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


# ============================================================
# 系统信息采集器
# ============================================================
class SystemCollector:

    @staticmethod
    def cpu_percent():
        try:
            return psutil.cpu_percent(interval=0.1)
        except Exception:
            return 0.0

    @staticmethod
    def cpu_freq():
        try:
            freq = psutil.cpu_freq()
            if freq and freq.current:
                return freq.current
        except Exception:
            pass
        return 0

    @staticmethod
    def cpu_temp():
        try:
            temps = psutil.sensors_temperatures()
            if not temps:
                return None
            for name in ("coretemp", "cpu_thermal", "k10temp", "acpitz"):
                if name in temps:
                    for entry in temps[name]:
                        return entry.current
            for entries in temps.values():
                for entry in entries:
                    return entry.current
        except Exception:
            pass
        return None

    @staticmethod
    def memory_percent():
        try:
            return psutil.virtual_memory().percent
        except Exception:
            return 0.0

    @staticmethod
    def memory_used_gb():
        try:
            return psutil.virtual_memory().used / (1024**3)
        except Exception:
            return 0.0

    @staticmethod
    def memory_total_gb():
        try:
            return psutil.virtual_memory().total / (1024**3)
        except Exception:
            return 0.0

    @staticmethod
    def disk_usage():
        result = []
        try:
            for part in psutil.disk_partitions():
                try:
                    usage = psutil.disk_usage(part.mountpoint)
                    result.append({
                        "mount": part.device,
                        "percent": usage.percent,
                        "used_gb": usage.used / (1024**3),
                        "total_gb": usage.total / (1024**3),
                    })
                except PermissionError:
                    pass
        except Exception:
            pass
        return result

    @staticmethod
    def disk_io():
        try:
            io = psutil.disk_io_counters()
            return io.read_bytes, io.write_bytes
        except Exception:
            return 0, 0

    @staticmethod
    def network_io():
        try:
            net = psutil.net_io_counters()
            return net.bytes_sent, net.bytes_recv
        except Exception:
            return 0, 0

    @staticmethod
    def battery():
        try:
            bat = psutil.sensors_battery()
            if bat is None:
                return None
            return {
                "percent": bat.percent,
                "plugged": bat.power_plugged,
                "charging": bat.power_plugged and bat.percent < 100,
                "remaining_secs": bat.secsleft if bat.secsleft != psutil.POWER_TIME_UNLIMITED else None,
            }
        except Exception:
            return None

    @staticmethod
    def boot_time():
        try:
            return datetime.fromtimestamp(psutil.boot_time())
        except Exception:
            return None


# ============================================================
# 告警管理器
# ============================================================
class AlertManager:

    def __init__(self, config):
        self.config = config
        self.last_alert_time = {}
        self.active_alerts = set()

    def should_alert(self, alert_type):
        if not self.config["alerts"]["enabled"]:
            return False
        cooldown = self.config["alerts"]["cooldown_seconds"]
        last = self.last_alert_time.get(alert_type, 0)
        return (time.time() - last) >= cooldown

    def trigger(self, alert_type, message):
        if not self.should_alert(alert_type):
            return False
        self.last_alert_time[alert_type] = time.time()
        self.active_alerts.add(alert_type)
        self._show_notification(alert_type, message)
        if self.config["alerts"]["sound"]:
            self._beep()
        return True

    def clear(self, alert_type):
        self.active_alerts.discard(alert_type)

    def _show_notification(self, alert_type, message):
        # 方式1：win10toast
        try:
            from win10toast import ToastNotifier
            toaster = ToastNotifier()
            toaster.show_toast(
                f"⚠ 笔记本告警 - {alert_type}",
                message,
                duration=5,
                threaded=True
            )
            return
        except ImportError:
            pass
        # 方式2：PowerShell 托盘通知（兜底）
        try:
            import subprocess
            ps_script = (
                f'Add-Type -AssemblyName System.Windows.Forms;'
                f'$n=New-Object System.Windows.Forms.NotifyIcon;'
                f'$n.Icon=[System.Drawing.SystemIcons]::Warning;'
                f'$n.BalloonTipTitle="笔记本监测告警";'
                f'$n.BalloonTipText="{message}";'
                f'$n.Visible=$true;'
                f'$n.ShowBalloonTip(5000);'
                f'Start-Sleep -Seconds 6;'
                f'$n.Dispose()'
            )
            subprocess.Popen(
                ["powershell", "-WindowStyle", "Hidden", "-Command", ps_script],
                creationflags=0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            )
        except Exception:
            pass

    @staticmethod
    def _beep():
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            print("\a", end="")


# ============================================================
# 实时折线图（Canvas 绘制，无外部依赖）
# ============================================================
class LineChart(ttk.Frame):

    def __init__(self, parent, title="图表", y_min=0, y_max=100,
                 lines_config=None, history_size=120, width=400, height=200):
        super().__init__(parent)
        self.title = title
        self.y_min = y_min
        self.y_max = y_max
        self.history_size = history_size
        self.lines_config = lines_config or {}

        self.data = {}
        for key in self.lines_config:
            self.data[key] = deque(maxlen=history_size)

        self.base_w = width
        self.base_h = height
        self.margin_left = 48
        self.margin_right = 20
        self.margin_top = 12
        self.margin_bottom = 28

        self.canvas = tk.Canvas(
            self, width=width, height=height,
            bg="#1a1a2e", highlightthickness=0
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)

    def push(self, key, value):
        if key not in self.data:
            self.data[key] = deque(maxlen=self.history_size)
        self.data[key].append(value)

    def draw(self):
        self.canvas.delete("all")
        w = self.canvas.winfo_width() or self.base_w
        h = self.canvas.winfo_height() or self.base_h

        ml, mr, mt, mb = self.margin_left, self.margin_right, self.margin_top, self.margin_bottom
        plot_l = ml
        plot_r = w - mr
        plot_t = mt
        plot_b = h - mb
        pw = plot_r - plot_l
        ph = plot_b - plot_t

        # 网格 + Y 轴刻度
        grid_c = "#2a2a4a"
        for i in range(5):
            y = plot_t + ph * i / 4
            self.canvas.create_line(plot_l, y, plot_r, y, fill=grid_c, dash=(3, 5))
            val = self.y_max - (self.y_max - self.y_min) * i / 4
            self.canvas.create_text(plot_l - 5, y, text=f"{val:.0f}", anchor=tk.E,
                                    fill="#8888aa", font=("Consolas", 8))

        # 标题
        self.canvas.create_text(w / 2, 4, text=self.title, anchor=tk.N,
                                fill="#ccccdd", font=("Microsoft YaHei", 10, "bold"))

        # 曲线
        legend_y = plot_t + 4
        for key, cfg in self.lines_config.items():
            pts = list(self.data.get(key, []))
            if len(pts) < 2:
                self.canvas.create_text(plot_r - 4, legend_y,
                                        text=f"—— {cfg['label']}",
                                        anchor=tk.E, fill=cfg["color"],
                                        font=("Consolas", 9))
                legend_y += 16
                continue

            coords = []
            n = len(pts)
            for i, val in enumerate(pts):
                x = plot_l + pw * i / max(n - 1, 1)
                cv = max(self.y_min, min(self.y_max, val))
                ratio = (cv - self.y_min) / (self.y_max - self.y_min) if self.y_max > self.y_min else 0
                y = plot_b - ph * ratio
                coords.extend([x, y])

            if len(coords) >= 4:
                self.canvas.create_line(*coords, fill=cfg["color"], width=1.8, smooth=True)

            # 末端数值
            if pts:
                cv = max(self.y_min, min(self.y_max, pts[-1]))
                ratio = (cv - self.y_min) / (self.y_max - self.y_min) if self.y_max > self.y_min else 0
                cy = plot_b - ph * ratio
                self.canvas.create_text(plot_r + 2, cy, text=f"{pts[-1]:.1f}",
                                        anchor=tk.W, fill=cfg["color"],
                                        font=("Consolas", 8, "bold"))

            legend_y += 16

        # 阈值虚线
        try:
            cfg = load_config()
            cpu_t = cfg["thresholds"]["cpu"]
            if self.y_min <= cpu_t <= self.y_max:
                ratio = (cpu_t - self.y_min) / (self.y_max - self.y_min)
                yl = plot_b - ph * ratio
                self.canvas.create_line(plot_l, yl, plot_r, yl,
                                        fill="#ff4444", dash=(6, 8), width=1)
                self.canvas.create_text(plot_l + 30, yl - 6, text=f"阈值 {cpu_t}%",
                                        fill="#ff4444", font=("Consolas", 7))
        except Exception:
            pass

        # 时间戳
        self.canvas.create_text(plot_r, plot_b + 16, text=datetime.now().strftime("%H:%M:%S"),
                                anchor=tk.E, fill="#666688", font=("Consolas", 8))


# ============================================================
# 主界面
# ============================================================
class MonitorApp:

    def __init__(self, root):
        self.root = root
        self.root.title("笔记本性能实时监测系统")
        self.root.geometry("1100x750")
        self.root.minsize(900, 650)
        self.root.configure(bg="#0f0f23")

        self._setup_styles()

        self.config = load_config()
        self.collector = SystemCollector()
        self.alert_manager = AlertManager(self.config)
        self.running = True
        self.sample_count = 0

        # I/O 差分
        self._last_disk_io = None
        self._last_disk_t = None
        self._last_net_io = None
        self._last_net_t = None

        self._build_ui()
        self._update_config_ui()

        self._data_lock = threading.Lock()
        self._latest_data = {}
        self._start_collector()
        self._refresh_ui()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---- 样式 ----
    def _setup_styles(self):
        self.s_title = {"bg": "#1a1a2e", "fg": "#00d4ff", "font": ("Microsoft YaHei", 10, "bold")}
        self.s_value = {"bg": "#1a1a2e", "fg": "#e0e0e0", "font": ("Consolas", 18, "bold")}
        self.s_status = {"bg": "#1a1a2e", "fg": "#8888aa", "font": ("Microsoft YaHei", 9)}

    # ---- UI 构建 ----
    def _build_ui(self):
        # 标题栏
        title_frame = tk.Frame(self.root, bg="#0f0f23", height=36)
        title_frame.pack(fill=tk.X, padx=10, pady=(8, 2))
        title_frame.pack_propagate(False)

        tk.Label(title_frame, text="\u2699 笔记本性能实时监测",
                 bg="#0f0f23", fg="#00d4ff",
                 font=("Microsoft YaHei", 15, "bold")).pack(side=tk.LEFT)
        self.alert_lbl = tk.Label(title_frame, text="\u25cf 监测中",
                                  bg="#0f0f23", fg="#00ff88", font=("Consolas", 11))
        self.alert_lbl.pack(side=tk.RIGHT, padx=10)
        tk.Label(title_frame, text=f"启动: {datetime.now().strftime('%H:%M:%S')}",
                 bg="#0f0f23", fg="#666688", font=("Consolas", 9)).pack(side=tk.RIGHT)

        # 主体
        main = tk.Frame(self.root, bg="#0f0f23")
        main.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        # 左侧卡片
        left = tk.Frame(main, bg="#0f0f23", width=300)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 5))
        left.pack_propagate(False)

        self.cpu_card = self._card(left, "CPU 处理器")
        self.cpu_val = tk.Label(self.cpu_card, text="0%", **self.s_value); self.cpu_val.pack()
        self.cpu_temp_lbl = tk.Label(self.cpu_card, text="温度: --", **self.s_status); self.cpu_temp_lbl.pack()
        self.cpu_freq_lbl = tk.Label(self.cpu_card, text="频率: -- MHz", **self.s_status); self.cpu_freq_lbl.pack()

        self.mem_card = self._card(left, "内存 RAM")
        self.mem_val = tk.Label(self.mem_card, text="0%", **self.s_value); self.mem_val.pack()
        self.mem_det = tk.Label(self.mem_card, text="0 / 0 GB", **self.s_status); self.mem_det.pack()

        self.disk_card = self._card(left, "磁盘存储")
        self.disk_txt = tk.Text(self.disk_card, bg="#1a1a2e", fg="#e0e0e0",
                                font=("Consolas", 10), height=4, relief=tk.FLAT,
                                borderwidth=0, wrap=tk.WORD)
        self.disk_txt.pack(fill=tk.X, padx=8, pady=4)
        self.disk_txt.insert("1.0", "加载中...")
        self.disk_txt.configure(state=tk.DISABLED)

        self.net_card = self._card(left, "网络流量")
        self.net_down = tk.Label(self.net_card, text="\u2193 0 KB/s", **self.s_status); self.net_down.pack()
        self.net_up = tk.Label(self.net_card, text="\u2191 0 KB/s", **self.s_status); self.net_up.pack()

        self.bat_card = self._card(left, "电池")
        self.bat_val = tk.Label(self.bat_card, text="--", **self.s_value); self.bat_val.pack()
        self.bat_st = tk.Label(self.bat_card, text="状态: --", **self.s_status); self.bat_st.pack()
        self.bat_tm = tk.Label(self.bat_card, text="剩余: --", **self.s_status); self.bat_tm.pack()

        # 右侧图表
        right = tk.Frame(main, bg="#0f0f23")
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        charts = tk.Frame(right, bg="#0f0f23")
        charts.pack(fill=tk.BOTH, expand=True)

        self.cpu_chart = LineChart(
            charts, title="CPU 使用率 %", y_min=0, y_max=100,
            lines_config={"cpu": {"label": "CPU", "color": "#00d4ff"}},
            history_size=self.config["monitor"]["history_seconds"],
            width=400, height=200
        )
        self.cpu_chart.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)

        self.mem_chart = LineChart(
            charts, title="内存使用率 %", y_min=0, y_max=100,
            lines_config={"memory": {"label": "RAM", "color": "#ffaa00"}},
            history_size=self.config["monitor"]["history_seconds"],
            width=400, height=200
        )
        self.mem_chart.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)

        # 底部控制
        ctrl = tk.Frame(right, bg="#0f0f23")
        ctrl.pack(fill=tk.X, pady=(6, 0))

        # 阈值设置
        tf = tk.LabelFrame(ctrl, text="告警阈值设置", bg="#1a1a2e", fg="#ccccdd",
                           font=("Microsoft YaHei", 9), padx=8, pady=6)
        tf.pack(fill=tk.X, pady=(0, 4))

        self.tvars = {}
        entries = [
            ("cpu", "CPU (%)", 90),
            ("memory", "内存 (%)", 85),
            ("disk", "磁盘 (%)", 90),
            ("battery_low", "低电量 (%)", 20),
            ("temperature", "温度 (°C)", 80),
        ]
        for i, (k, lbl, dv) in enumerate(entries):
            tk.Label(tf, text=lbl, bg="#1a1a2e", fg="#aaaaaa",
                     font=("Microsoft YaHei", 9)).grid(row=0, column=i*2, padx=4, sticky=tk.W)
            v = tk.StringVar(value=str(dv))
            self.tvars[k] = v
            s = ttk.Spinbox(tf, textvariable=v, from_=0, to=100, width=5, font=("Consolas", 10))
            s.grid(row=0, column=i*2+1, padx=(2, 10))
            s.bind("<FocusOut>", lambda e, kk=k: self._on_thresh_change(kk))

        tk.Button(tf, text="应用", command=self._apply_thresholds,
                  bg="#00d4ff", fg="#0f0f23", font=("Microsoft YaHei", 9, "bold"),
                  relief=tk.FLAT, padx=12).grid(row=0, column=10, padx=10)

        # 告警日志
        lf = tk.LabelFrame(ctrl, text="告警日志", bg="#1a1a2e", fg="#ccccdd",
                           font=("Microsoft YaHei", 9), padx=8, pady=4)
        lf.pack(fill=tk.X)

        self.log_txt = tk.Text(lf, bg="#0f0f23", fg="#aaaaaa",
                               font=("Consolas", 9), height=3, relief=tk.FLAT,
                               borderwidth=0, state=tk.DISABLED)
        self.log_txt.pack(fill=tk.X)

    def _card(self, parent, title):
        f = tk.Frame(parent, bg="#1a1a2e", highlightbackground="#2a2a4a", highlightthickness=1)
        f.pack(fill=tk.X, pady=3, ipady=6)
        tk.Label(f, text=title, **self.s_title).pack(anchor=tk.W, padx=10, pady=(6, 2))
        return f

    # ---- 配置 ----
    def _update_config_ui(self):
        for k, v in self.tvars.items():
            val = self.config["thresholds"].get(k)
            if val is not None:
                v.set(str(val))

    def _on_thresh_change(self, key):
        try:
            val = int(self.tvars[key].get())
            self.config["thresholds"][key] = max(0, min(100, val))
        except ValueError:
            pass

    def _apply_thresholds(self):
        for k, v in self.tvars.items():
            try:
                self.config["thresholds"][k] = max(0, min(100, int(v.get())))
            except ValueError:
                v.set(str(self.config["thresholds"][k]))
        save_config(self.config)
        self.alert_manager.config = self.config
        self._log(f"\u2713 阈值已更新")

    def _log(self, msg, color="#aaaaaa"):
        self.log_txt.configure(state=tk.NORMAL)
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_txt.insert(tk.END, f"[{ts}] {msg}\n")
        self.log_txt.tag_add(color, f"end-2l", f"end-1l")
        self.log_txt.tag_configure(color, foreground=color)
        self.log_txt.see(tk.END)
        self.log_txt.configure(state=tk.DISABLED)

    # ---- 采集线程 ----
    def _start_collector(self):
        def loop():
            while self.running:
                d = {}
                try:
                    d["cpu"] = self.collector.cpu_percent()
                    d["cpu_freq"] = self.collector.cpu_freq()
                    d["cpu_temp"] = self.collector.cpu_temp()
                    d["memory"] = self.collector.memory_percent()
                    d["memory_used"] = self.collector.memory_used_gb()
                    d["memory_total"] = self.collector.memory_total_gb()
                    d["disk_usage"] = self.collector.disk_usage()
                    d["battery"] = self.collector.battery()

                    now = time.time()

                    dk = self.collector.disk_io()
                    if self._last_disk_io and self._last_disk_t:
                        dt = now - self._last_disk_t
                        d["disk_read"] = (dk[0] - self._last_disk_io[0]) / dt if dt > 0 else 0
                        d["disk_write"] = (dk[1] - self._last_disk_io[1]) / dt if dt > 0 else 0
                    else:
                        d["disk_read"] = d["disk_write"] = 0
                    self._last_disk_io = dk
                    self._last_disk_t = now

                    nt = self.collector.network_io()
                    if self._last_net_io and self._last_net_t:
                        dt = now - self._last_net_t
                        d["net_sent"] = (nt[0] - self._last_net_io[0]) / dt if dt > 0 else 0
                        d["net_recv"] = (nt[1] - self._last_net_io[1]) / dt if dt > 0 else 0
                    else:
                        d["net_sent"] = d["net_recv"] = 0
                    self._last_net_io = nt
                    self._last_net_t = now

                except Exception:
                    pass

                with self._data_lock:
                    self._latest_data = d
                    self.sample_count += 1

                time.sleep(self.config["monitor"]["interval_ms"] / 1000.0)

        self._col_thread = threading.Thread(target=loop, daemon=True)
        self._col_thread.start()

    # ---- UI 刷新 ----
    def _refresh_ui(self):
        with self._data_lock:
            d = self._latest_data.copy() if self._latest_data else {}
        if d:
            self._update_values(d)
            self._update_charts(d)
            self._check_alerts(d)

        self.alert_lbl.configure(
            text="\u26a0 告警中" if self.alert_manager.active_alerts else "\u25cf 监测中",
            fg="#ff4444" if self.alert_manager.active_alerts else "#00ff88"
        )

        self.root.after(self.config["monitor"]["interval_ms"], self._refresh_ui)

    def _update_values(self, d):
        # CPU
        cpu = d["cpu"]
        th = self.config["thresholds"]["cpu"]
        self.cpu_val.configure(text=f"{cpu:.1f}%",
                               foreground="#ff4444" if cpu >= th else ("#ffaa00" if cpu >= th*0.7 else "#00ff88"))

        temp = d.get("cpu_temp")
        self.cpu_temp_lbl.configure(text=f"温度: {temp:.0f}\u00b0C" if temp is not None else "温度: N/A")

        self.cpu_freq_lbl.configure(text=f"频率: {d['cpu_freq']:.0f} MHz")

        # 内存
        mem = d["memory"]
        th_m = self.config["thresholds"]["memory"]
        self.mem_val.configure(text=f"{mem:.1f}%",
                               foreground="#ff4444" if mem >= th_m else ("#ffaa00" if mem >= th_m*0.7 else "#00ff88"))
        self.mem_det.configure(text=f"{d['memory_used']:.1f} / {d['memory_total']:.1f} GB")

        # 磁盘
        lines = []
        for di in d["disk_usage"]:
            pct = di["percent"]
            bar = "\u2588" * int(pct/5) + "\u2591" * (20 - int(pct/5))
            mkr = "\u26ab" if pct >= self.config["thresholds"]["disk"] else "\u2705"
            lines.append(f"{mkr} {di['mount']}: {pct:.1f}% [{bar}]")
            lines.append(f"   {di['used_gb']:.1f} / {di['total_gb']:.1f} GB")
        self.disk_txt.configure(state=tk.NORMAL)
        self.disk_txt.delete("1.0", tk.END)
        self.disk_txt.insert("1.0", "\n".join(lines) if lines else "无数据")
        self.disk_txt.configure(state=tk.DISABLED)

        # 网络
        self.net_down.configure(text=self._fmt_speed(d.get("net_recv", 0), "\u2193"))
        self.net_up.configure(text=self._fmt_speed(d.get("net_sent", 0), "\u2191"))

        # 电池
        bat = d.get("battery")
        if bat:
            pct = bat["percent"]
            self.bat_val.configure(text=f"{pct}%")
            self.bat_st.configure(text=f"状态: {'\u26a1 充电中' if bat['charging'] else ('\U0001f50c 已接通' if bat['plugged'] else '\U0001f50b 放电中')}")
            r = bat["remaining_secs"]
            if r is not None:
                hh, mm = int(r//3600), int((r%3600)//60)
                self.bat_tm.configure(text=f"剩余: {hh}时{mm}分")
            else:
                self.bat_tm.configure(text="剩余: 计算中...")
            thr_b = self.config["thresholds"]["battery_low"]
            if not bat["plugged"] and pct <= thr_b:
                self.bat_val.configure(foreground="#ff4444")
            elif not bat["plugged"] and pct <= thr_b + 10:
                self.bat_val.configure(foreground="#ffaa00")
            else:
                self.bat_val.configure(foreground="#e0e0e0")
        else:
            self.bat_val.configure(text="N/A")
            self.bat_st.configure(text="状态: 无电池")
            self.bat_tm.configure(text="剩余: --")

    def _update_charts(self, d):
        self.cpu_chart.push("cpu", d["cpu"])
        self.mem_chart.push("memory", d["memory"])
        self.cpu_chart.draw()
        self.mem_chart.draw()

    def _check_alerts(self, d):
        alerts = []

        if d["cpu"] >= self.config["thresholds"]["cpu"]:
            alerts.append(("CPU", f"CPU 使用率过高: {d['cpu']:.1f}%"))
        else:
            self.alert_manager.clear("CPU")

        if d["memory"] >= self.config["thresholds"]["memory"]:
            alerts.append(("内存", f"内存使用率过高: {d['memory']:.1f}%"))
        else:
            self.alert_manager.clear("内存")

        for di in d["disk_usage"]:
            if di["percent"] >= self.config["thresholds"]["disk"]:
                alerts.append(("磁盘", f"{di['mount']} 使用率过高: {di['percent']:.1f}%"))
                break
        else:
            self.alert_manager.clear("磁盘")

        bat = d.get("battery")
        if bat and not bat["plugged"] and bat["percent"] <= self.config["thresholds"]["battery_low"]:
            alerts.append(("电池", f"电量过低: {bat['percent']}%"))
        elif bat:
            self.alert_manager.clear("电池")

        temp = d.get("cpu_temp")
        if temp is not None and temp >= self.config["thresholds"]["temperature"]:
            alerts.append(("温度", f"CPU 温度过高: {temp:.0f}\u00b0C"))
        elif temp is not None:
            self.alert_manager.clear("温度")

        for at, msg in alerts:
            if self.alert_manager.trigger(at, msg):
                self._log(f"\u26a0 {msg}", "#ff4444")

    @staticmethod
    def _fmt_speed(bps, prefix=""):
        if bps >= 1048576:
            return f"{prefix} {bps/1048576:.1f} MB/s"
        if bps >= 1024:
            return f"{prefix} {bps/1024:.1f} KB/s"
        return f"{prefix} {bps:.0f} B/s"

    def _on_close(self):
        self.running = False
        save_config(self.config)
        self.root.destroy()


# ============================================================
def main():
    root = tk.Tk()
    try:
        root.iconbitmap(default="")
    except Exception:
        pass
    MonitorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
