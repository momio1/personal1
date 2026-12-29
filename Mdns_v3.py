"""Anunciador mDNS con pestañas: varias URL fijas."""
import json
import queue
import re
import socket
import socketserver
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

from zeroconf import IPVersion, ServiceInfo, Zeroconf

POLL_SECONDS = 5.0
SETTINGS = Path.home() / ".anunciador_mdns.json"
BLACK, PANEL, GREEN = "#000000", "#0c140f", "#22e56b"
WHITE, MUTED, FONT = "#ffffff", "#7d9487", "Segoe UI"


def get_local_ip() -> str | None:
    """IPv4 de la interfaz con salida a la red (no envía datos)."""
    # La segunda dirección sirve en redes privadas sin ruta a Internet.
    for target in ("8.8.8.8", "10.255.255.255"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 80))
                ip = sock.getsockname()[0]
            if not ip.startswith(("127.", "0.")):
                return ip
        except OSError:
            continue
    return None


def is_https(cfg: dict) -> bool:
    return "_https." in cfg["type"] or cfg["port"] == 443


def public_port(cfg: dict) -> int:
    """Puerto que usan los clientes: 80/443 si se quiere omitir."""
    if cfg.get("hide_port"):
        return 443 if is_https(cfg) else 80
    return cfg["port"]


def build_url(cfg: dict, host: str) -> str:
    scheme = "https" if is_https(cfg) else "http"
    default = 443 if is_https(cfg) else 80
    number = public_port(cfg)
    port = "" if number == default else f":{number}"
    path = "/" + str(cfg["props"].get("path", "/")).strip().lstrip("/")
    return f"{scheme}://{host.rstrip('.')}{port}{path}"


def make_info(cfg: dict, ip: str, name: str | None = None) -> ServiceInfo:
    return ServiceInfo(
        type_=cfg["type"],
        name=name or f"{cfg['name']}.{cfg['type']}",
        addresses=[socket.inet_aton(ip)],
        port=public_port(cfg),
        properties=cfg["props"],
        server=cfg["server"],
    )


def port_is_open(ip: str, port: int) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=1):
            return True
    except OSError:
        return False


def pipe(source: socket.socket, dest: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            dest.sendall(data)
        dest.shutdown(socket.SHUT_WR)
    except OSError:
        for sock in (source, dest):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class ForwardHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        try:
            upstream = socket.create_connection(("127.0.0.1", self.server.target), timeout=5)
        except OSError:
            return
        with upstream:
            upstream.settimeout(None)
            back = threading.Thread(target=pipe, args=(upstream, self.request), daemon=True)
            back.start()
            pipe(self.request, upstream)
            back.join()


class Forwarder(socketserver.ThreadingTCPServer):
    """Recibe en ip:puerto y reenvía a 127.0.0.1:target (sirve para WebSockets)."""

    daemon_threads = True

    def __init__(self, ip: str, port: int, target: int) -> None:
        super().__init__((ip, port), ForwardHandler)
        self.target = target
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.shutdown()
        self.server_close()


class Advertiser(threading.Thread):
    """Hilo que usa Zeroconf. Habla con la interfaz mediante colas."""

    def __init__(self, cfg: dict, events: queue.Queue) -> None:
        super().__init__(daemon=True)
        self.cfg = cfg
        self.events = events
        self.commands: queue.Queue = queue.Queue()
        self.zc: Zeroconf | None = None
        self.info: ServiceInfo | None = None
        self.ip: str | None = None
        self.forwarder: Forwarder | None = None

    def log(self, msg: str) -> None:
        self.events.put(("log", msg))

    def _register(self, ip: str) -> None:
        port = public_port(self.cfg)
        if port != self.cfg["port"]:
            try:
                self.forwarder = Forwarder(ip, port, self.cfg["port"])
            except OSError as exc:
                raise OSError(f"No se pudo abrir el puerto {port}: {exc}") from exc
        try:
            self._start_zeroconf(ip)
        except Exception:
            self._stop_forwarder()
            raise

    def _stop_forwarder(self) -> None:
        if self.forwarder:
            self.forwarder.close()
            self.forwarder = None

    def _start_zeroconf(self, ip: str) -> None:
        zc = Zeroconf(interfaces=[ip], ip_version=IPVersion.V4Only)
        try:
            info = make_info(self.cfg, ip)
            zc.register_service(info, allow_name_change=True)
        except Exception:
            zc.close()
            raise
        self.zc, self.info, self.ip = zc, info, ip
        self._announce()

    def _announce(self) -> None:
        mdns = build_url(self.cfg, self.cfg["server"])
        direct = build_url(self.cfg, self.ip)
        self.events.put(("urls", self.ip, mdns, direct))
        self.log(f"Anunciando: {mdns}  |  por IP: {direct}")
        host = "127.0.0.1" if self.forwarder else self.ip
        if not port_is_open(host, self.cfg["port"]):
            self.log(f"AVISO: nada responde en {host}:{self.cfg['port']}. "
                     "Inicia tu servidor web (debe escuchar en 0.0.0.0).")

    def _close(self) -> None:
        self._stop_forwarder()
        if not self.zc:
            return
        try:
            self.zc.unregister_service(self.info)
        except Exception as exc:
            self.log(f"Aviso al desregistrar: {exc}")
        finally:
            self.zc.close()
            self.zc = self.info = self.ip = None

    def run(self) -> None:
        try:
            ip = get_local_ip()
            if not ip:
                raise OSError("No se detectó una red local.")
            self._register(ip)
            self.events.put(("running",))
            while True:
                try:
                    command = self.commands.get(timeout=POLL_SECONDS)
                except queue.Empty:
                    self._check_ip()
                    continue
                if command is None:
                    break
                self._update(command)
        except Exception as exc:
            self.log(f"Error: {exc}")
            self.events.put(("error", str(exc)))
        finally:
            self._close()
            self.events.put(("stopped",))

    def _check_ip(self) -> None:
        ip = get_local_ip()
        if not ip or ip == self.ip:
            return
        self.log(f"La IP cambió a {ip}; registrando de nuevo.")
        try:
            self._close()
            self._register(ip)
        except Exception as exc:
            self.log(f"No se pudo registrar, se reintentará: {exc}")

    def _update(self, cfg: dict) -> None:
        if not self.zc:
            self.cfg = cfg
            return
        old_cfg, ip = self.cfg, self.ip
        try:
            self._close()
            self.cfg = cfg
            self._register(ip)
            self.log("Configuración actualizada.")
        except Exception as exc:
            self.log(f"Error al actualizar: {exc}")
            self.cfg = old_cfg
            try:
                self._register(ip)
            except Exception as retry_exc:
                self.log(f"Se reintentará: {retry_exc}")
                self.ip = None


class Widgets:
    """Piezas visuales compartidas."""

    def _card(self, parent, title: str, expand: bool = False) -> tk.Frame:
        """Ventana con borde blanco, tres puntos y sombra verde desplazada."""
        shadow = tk.Frame(parent, bg=GREEN)
        shadow.pack(fill="both" if expand else "x", expand=expand, padx=16, pady=6)
        card = tk.Frame(shadow, bg=PANEL, highlightthickness=2,
                        highlightbackground=WHITE, highlightcolor=WHITE)
        card.pack(fill="both", expand=True, padx=(0, 6), pady=(0, 6))
        head = tk.Frame(card, bg=PANEL)
        head.pack(fill="x", padx=10, pady=3)
        for color in ("#ff5f57", "#febc2e", GREEN):
            tk.Label(head, text="●", fg=color, bg=PANEL, font=(FONT, 11)).pack(side="left")
        tk.Label(head, text=title, fg=WHITE, bg=PANEL,
                 font=(FONT, 10, "bold")).pack(side="left", padx=10)
        tk.Frame(card, bg=WHITE, height=2).pack(fill="x")
        body = tk.Frame(card, bg=PANEL)
        body.pack(fill="both", expand=True, padx=10, pady=6)
        return body

    def _button(self, parent, text: str, command, state: str = "normal") -> tk.Button:
        return tk.Button(
            parent, text=text, command=command, state=state, cursor="hand2",
            bg=GREEN, fg=BLACK, activebackground=WHITE, activeforeground=BLACK,
            disabledforeground="#14532d", relief="flat", bd=0,
            font=(FONT, 10, "bold"), padx=14, pady=4)

    def _entry(self, parent, var: tk.StringVar) -> tk.Entry:
        return tk.Entry(
            parent, textvariable=var, bg=BLACK, fg=WHITE, insertbackground=GREEN,
            disabledbackground=PANEL, disabledforeground=MUTED,
            readonlybackground=BLACK, relief="flat", font=(FONT, 10),
            highlightthickness=2, highlightbackground="#3f5247", highlightcolor=GREEN)

    def _label(self, parent, text: str = "", **options) -> tk.Label:
        options = {"bg": PANEL, "fg": WHITE, "font": (FONT, 10), **options}
        return tk.Label(parent, text=text, **options)

class ServiceTab(tk.Frame, Widgets):
    """Una pestaña con su propio anuncio, independiente de la otra."""

    FIELDS = (
        ("name", "Nombre del servicio:", "My App"),
        ("type", "Tipo:", "_http._tcp.local."),
        ("server", "Nombre del host:", "myapp"),
        ("port", "Puerto de tu servidor:", "8096"),
        ("props", "Propiedades (JSON):", '{"path": "/", "version": "1.0"}'),
    )

    def __init__(self, parent, app, saved: dict) -> None:
        super().__init__(parent, bg=BLACK)
        self.app, self.saved = app, saved
        self.removing = False
        self.events: queue.Queue = queue.Queue()
        self.worker: Advertiser | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        saved = self.saved
        defaults = {key: default for key, _, default in self.FIELDS}

        form = self._card(self, "Configuración")
        form.columnconfigure(1, weight=1)
        self.vars, self.entries = {}, {}
        for row, (key, label, _) in enumerate(self.FIELDS):
            self._label(form, label).grid(row=row, column=0, sticky="w", pady=2)
            self.vars[key] = tk.StringVar(value=saved.get(key, defaults[key]))
            self.entries[key] = self._entry(form, self.vars[key])
            self.entries[key].grid(row=row, column=1, sticky="ew", padx=8, pady=2, ipady=2,
                                   columnspan=1 if key == "server" else 2)
            if key == "server":
                self._label(form, ".local", fg=GREEN, font=(FONT, 11, "bold")).grid(
                    row=row, column=2, sticky="w")

        self.hide_port = tk.BooleanVar(value=saved.get("hide_port", True))
        tk.Checkbutton(
            form, text="Entrar sin escribir el puerto (usa el 80)", variable=self.hide_port,
            bg=PANEL, fg=WHITE, selectcolor=BLACK, activebackground=PANEL,
            activeforeground=GREEN, font=(FONT, 10), highlightthickness=0,
        ).grid(row=len(self.FIELDS), column=1, columnspan=2, sticky="w", padx=4)

        links = self._card(self, "Direcciones")
        links.columnconfigure(1, weight=1)
        self.ip_var = tk.StringVar(value=get_local_ip() or "sin red")
        self.mdns_var, self.direct_var = tk.StringVar(), tk.StringVar()
        self._label(links, "IP detectada:").grid(row=0, column=0, sticky="w")
        self._label(links, textvariable=self.ip_var, fg=GREEN).grid(
            row=0, column=1, sticky="w", padx=8)
        for row, (label, var) in enumerate(
            (("URL .local:", self.mdns_var), ("URL por IP:", self.direct_var)), start=1
        ):
            self._label(links, label).grid(row=row, column=0, sticky="w")
            entry = self._entry(links, var)
            entry.configure(state="readonly")
            entry.grid(row=row, column=1, sticky="ew", padx=8, pady=2, ipady=2)
            self._button(links, "Copiar", lambda v=var: self.copy(v)).grid(row=row, column=2)

        bar = tk.Frame(self, bg=BLACK)
        bar.pack(fill="x", padx=16, pady=6)
        self.start_btn = self._button(bar, "Iniciar anuncio", self.start)
        self.stop_btn = self._button(bar, "Detener", self.stop, "disabled")
        self.update_btn = self._button(bar, "Actualizar", self.update_service, "disabled")
        close_btn = self._button(bar, "Cerrar ✕", lambda: self.app.remove_tab(self))
        for button in (self.start_btn, self.stop_btn, self.update_btn, close_btn):
            button.pack(side="left", padx=(0, 8))
        self.status_var = tk.StringVar(value="Estado: Detenido")
        self._label(bar, textvariable=self.status_var, bg=BLACK, fg=GREEN,
                    font=(FONT, 10, "bold")).pack(side="right")

    def data(self) -> dict:
        data = {key: var.get() for key, var in self.vars.items()}
        data["hide_port"] = self.hide_port.get()
        return data

    def title(self) -> str:
        return self.vars["server"].get().strip()[:14] or "sin nombre"

    def read_config(self) -> dict | None:
        try:
            values = {k: v.get().strip() for k, v in self.vars.items()}
            if not all(values[k] for k in ("name", "type", "server", "port")):
                raise ValueError("Nombre, tipo, host y puerto son obligatorios.")
            values["type"] = values["type"].rstrip(".") + "."
            host = values["server"].lower()
            if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", host):
                raise ValueError(
                    "Nombre del host: solo letras sin acento, números y guiones, "
                    "sin puntos ni espacios.")
            values["server"] = f"{host}.local."
            values["port"] = int(values["port"])
            if not 1 <= values["port"] <= 65535:
                raise ValueError("El puerto debe estar entre 1 y 65535.")
            props = json.loads(values["props"] or "{}")
            if not isinstance(props, dict):
                raise ValueError("Las propiedades deben ser un objeto JSON.")
            values["props"] = {str(k): str(v) for k, v in props.items()}
            values["hide_port"] = self.hide_port.get()
            return values
        except ValueError as exc:
            messagebox.showerror("Error de configuración", str(exc))
            return None

    def _lock(self, state: str) -> None:
        for key in ("name", "type"):
            self.entries[key].configure(state=state)

    def start(self) -> None:
        cfg = self.read_config()
        if not cfg:
            return
        self.app.save()
        self.start_btn.configure(state="disabled")
        self._lock("disabled")
        self.status_var.set("Estado: Iniciando...")
        self.worker = Advertiser(cfg, self.events)
        self.worker.start()

    def stop(self) -> None:
        if self.worker:
            self.worker.commands.put(None)
        self.stop_btn.configure(state="disabled")
        self.update_btn.configure(state="disabled")

    def update_service(self) -> None:
        cfg = self.read_config()
        if cfg and self.worker:
            self.app.save()
            self.worker.commands.put(cfg)

    def copy(self, var: tk.StringVar) -> None:
        if var.get():
            self.clipboard_clear()
            self.clipboard_append(var.get())

    def log(self, msg: str) -> None:
        self.app.log(f"[{self.title()}] {msg}")

    def process_events(self) -> None:
        while not self.events.empty():
            kind, *data = self.events.get()
            if kind == "log":
                self.log(data[0])
            elif kind == "urls":
                for var, value in zip((self.ip_var, self.mdns_var, self.direct_var), data):
                    var.set(value)
            elif kind == "running":
                self.stop_btn.configure(state="normal")
                self.update_btn.configure(state="normal")
                self.status_var.set("Estado: Anunciando")
            elif kind == "error" and not self.app.closing:
                messagebox.showerror(f"Zeroconf ({self.title()})", data[0])
            elif kind == "stopped":
                self._stopped()
    def _stopped(self) -> None:
        self.worker = None
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.update_btn.configure(state="disabled")
        self._lock("normal")
        self.status_var.set("Estado: Detenido")
        self.mdns_var.set("")
        self.direct_var.set("")
        self.log("Servicio detenido.")


class App(Widgets):
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.closing = False
        root.title("Anunciador mDNS")
        root.geometry("680x780")
        root.minsize(620, 720)
        root.configure(bg=BLACK)

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TNotebook", background=BLACK, borderwidth=0)
        style.configure("TNotebook.Tab", background=PANEL, foreground=WHITE,
                        font=(FONT, 10, "bold"), padding=(18, 5))
        style.map("TNotebook.Tab", background=[("selected", GREEN)],
                  foreground=[("selected", BLACK)])

        self._label(root, "Anunciador mDNS", bg=BLACK,
                    font=(FONT, 22, "bold")).pack(anchor="w", padx=16, pady=(8, 4))
        notebook = ttk.Notebook(root)
        notebook.pack(fill="x", padx=8)
        self.notebook = notebook
        self.tabs = []
        self.plus = tk.Frame(notebook, bg=BLACK)
        notebook.add(self.plus, text="+")
        for saved in self._load() or [{}]:
            self.add_tab(saved)
        notebook.select(self.tabs[0])
        notebook.bind("<<NotebookTabChanged>>", self._tab_changed)
        root.bind("<Control-t>", lambda event: self.add_tab())

        log = self._card(root, "Registro", expand=True)
        self.log_box = scrolledtext.ScrolledText(
            log, height=4, state="disabled", bg=BLACK, fg="#86efac",
            relief="flat", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True)

        root.protocol("WM_DELETE_WINDOW", self.close)
        self._poll()

    def _load(self) -> list:
        try:
            data = json.loads(SETTINGS.read_text(encoding="utf-8"))
            tabs = data.get("tabs", [data])  # también lee el formato anterior
            return [tab for tab in tabs if isinstance(tab, dict)]
        except (OSError, ValueError, AttributeError, TypeError):
            return []

    def save(self) -> None:
        data = {"tabs": [tab.data() for tab in self.tabs if not tab.removing]}
        try:
            SETTINGS.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError as exc:
            self.log(f"No se pudo guardar la configuración: {exc}")

    def _new_config(self) -> dict:
        """Nombre, host y puerto que no usa ninguna pestaña abierta."""
        hosts = {tab.vars["server"].get() for tab in self.tabs}
        ports = {tab.vars["port"].get() for tab in self.tabs}
        number, port = 2, 8097
        while f"myapp{number}" in hosts:
            number += 1
        while str(port) in ports:
            port += 1
        return {"name": f"My App {number}", "server": f"myapp{number}",
                "port": str(port), "hide_port": False}

    def add_tab(self, saved: dict | None = None) -> None:
        if saved is None:
            saved = self._new_config()
        tab = ServiceTab(self.notebook, self, saved)
        self.tabs.append(tab)
        self.notebook.insert(self.plus, tab, text=tab.title())
        tab.vars["server"].trace_add(
            "write", lambda *_: self.notebook.tab(tab, text=tab.title()))
        self.notebook.select(tab)

    def _tab_changed(self, event) -> None:
        if self.notebook.select() == str(self.plus):
            self.add_tab()

    def remove_tab(self, tab) -> None:
        others = [t for t in self.tabs if t is not tab and not t.removing]
        if not others:
            messagebox.showinfo("Pestañas", "Debe quedar al menos una pestaña.")
            return
        if not messagebox.askyesno("Cerrar pestaña",
                                   f"¿Cerrar «{tab.title()}» y borrar su configuración?"):
            return
        tab.removing = True
        self.notebook.select(others[-1])  # evita que quede seleccionado el «+»
        self.notebook.forget(tab)
        tab.stop()
        self.save()

    def log(self, msg: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", msg + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _poll(self) -> None:
        for tab in list(self.tabs):
            tab.process_events()
            if tab.removing and not tab.worker:
                self.tabs.remove(tab)
                tab.destroy()
        if self.closing and not any(tab.worker for tab in self.tabs):
            self.root.destroy()
        else:
            self.root.after(100, self._poll)

    def close(self) -> None:
        self.closing = True
        self.save()
        for tab in self.tabs:
            tab.stop()  # La ventana se cierra cuando los hilos terminan.


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
