import base64, html, json, queue, re, time, urllib.error, urllib.parse, urllib.request
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import ttk, filedialog

try:
    from Crypto.Cipher import AES  # solo para nombres de MEGA
except ImportError:
    AES = None

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def pedir(url, data=None):
    req = urllib.request.Request(url, data=data, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "ignore")


def b64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def es_embed(url):
    return bool(re.search(r"/embed|/e/", url))


def normal(url):
    """Convierte un embed de mp4upload o MEGA en enlace normal."""
    url = re.sub(r"(mp4upload\.com)/embed-(\w+)\.html", r"\1/\2", url)
    return url.replace("mega.nz/embed/", "mega.nz/file/")


def nombre_mega(url):
    if AES is None:
        return "(MEGA: falta pycryptodome)"
    url = urllib.parse.unquote(url)
    if re.search(r"/folder/|#F!", url):
        return "(MEGA: es una carpeta)"
    m = re.search(r"(?:file/|embed/|#!|embed#!)([\w-]{8})[#!]([\w-]{43})", url)
    if not m:
        return "(MEGA: enlace incompleto o sin clave)"
    fid, clave = m.groups()
    k = b64(clave)
    aes = bytes(a ^ b for a, b in zip(k[:16], k[16:32]))
    cuerpo = json.dumps([{"a": "g", "p": fid}]).encode()
    for intento in range(4):
        res = json.loads(pedir("https://g.api.mega.co.nz/cs", cuerpo))
        res = res[0] if isinstance(res, list) else res
        if res not in (-3, -4):  # servidor ocupado o demasiadas consultas
            break
        time.sleep(2 ** intento)
    if not isinstance(res, dict):
        return "(MEGA: caído)" if res in (-9, -16) else f"(MEGA: código {res})"
    attr = AES.new(aes, AES.MODE_CBC, bytes(16)).decrypt(b64(res["at"]))
    if not attr.startswith(b"MEGA{"):
        return "(MEGA: clave incorrecta)"
    return json.JSONDecoder().raw_decode(attr[4:].decode("utf-8", "ignore"))[0]["n"]


def nombre_1fichier(url):
    cuerpo = urllib.parse.urlencode({"links[]": url}).encode()
    partes = pedir("https://1fichier.com/check_links.pl", cuerpo).strip().split(";")
    return partes[1] if len(partes) >= 3 else "(caído o sin nombre)"


TURNO_MP4 = threading.Lock()
PAUSA_MP4 = 4  # segundos entre consultas; súbelo si sigue saliendo error


def nombre_mp4upload(url):
    ident = re.search(r"mp4upload\.com/(?:embed-)?(\w+)", url).group(1)
    for pagina_url in (f"https://www.mp4upload.com/embed-{ident}.html",
                       f"https://www.mp4upload.com/{ident}"):
        with TURNO_MP4:  # una consulta a la vez
            time.sleep(PAUSA_MP4)
            pagina = pedir(pagina_url)
        m = re.search(r"\d+_\d+(?:_(?:SUB|DUB))?\.(?:mp4|mkv)", pagina, re.I)
        if m:
            return m.group(0)
    return "(sin nombre)"


def nombre_web(url):
    pagina = pedir(normal(url))
    salto = re.search(r"window\.location\.href\s*=\s*'(https?://[^']+)'", pagina)
    if salto and len(pagina) < 5000:  # VOE redirige con JavaScript
        pagina = pedir(salto.group(1))
    archivo = re.search(r"[\w\-. \[\]()]+\.(?:mp4|mkv)", pagina, re.I)
    for patron in (r'name="fname"\s+value="([^"]+)"',
                   r'property="og:title"\s+content="([^"]+)"',
                   r"<title>(.*?)</title>"):
        m = re.search(patron, pagina, re.I | re.S)
        if m and re.search(r"\.(mp4|mkv)|_\d", m.group(1), re.I):
            return html.unescape(m.group(1)).strip()
    return archivo.group(0).strip() if archivo else "(sin nombre)"


def obtener_nombre(url):
    try:
        if "mega.nz" in url or "mega.co.nz" in url:
            return nombre_mega(url)
        if "1fichier.com" in url:
            return nombre_1fichier(url)
        if "mp4upload.com" in url:
            return nombre_mp4upload(url)
        return nombre_web(url)
    except Exception as e:
        return f"(error: {type(e).__name__} {getattr(e, 'code', '')})"


def idioma(nombre):
    m = re.search(r"(?<![a-z])(sub|dub)(?![a-z])", nombre, re.I)
    return m.group(1).upper() if m else "?"


def orden(f):
    return (f["serie"], [int(t) if t.isdigit() else t.lower()
                         for t in re.split(r"(\d+)", f["nombre"])], f["host"])


def leer(ruta):
    crudo = ruta.read_bytes()
    cod = "utf-16" if crudo[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return crudo.decode(cod, "ignore")


PRIORIDAD = ("mega", "1fichier", "mp4upload", "voe", "byse")


def capitulo(f):
    m = (re.match(r"\d+_(\d+)(?!\d)", f["nombre"])
         or re.match(r"(\d+)(?=[_.])", f["nombre"]))  # ej. 735_SUB.mp4
    return (f["serie"], int(m.group(1)), f["idioma"]) if m else None


def uno_por_capitulo(filas, preferido):
    def puesto(f):
        if f["host"] == preferido:
            return -1
        return next((i for i, h in enumerate(PRIORIDAD) if h in f["host"]), len(PRIORIDAD))

    elegidos = {}
    for f in filas:
        clave = capitulo(f)
        if clave and (clave not in elegidos or puesto(f) < puesto(elegidos[clave])):
            elegidos[clave] = f
    return list(elegidos.values())


try:
    from PIL import Image, ImageTk  # solo para la portada
except ImportError:
    Image = None

FICHAS = {}


def ficha(carpeta):
    """buscar_anime con memoria, para no repetir consultas."""
    if carpeta not in FICHAS:
        datos = buscar_anime(carpeta)
        if datos[0].startswith("(error"):
            return datos
        FICHAS[carpeta] = datos
    return FICHAS[carpeta]


def extras(m):
    """Resume OVAs, especiales y películas relacionados."""
    grupos = {}
    for rel in m["relations"]["edges"]:
        n = rel["node"]
        if n["type"] == "ANIME" and n["format"] in ("OVA", "ONA", "SPECIAL", "MOVIE"):
            grupos.setdefault(n["format"], []).append(n["episodes"] or 0)
    return ", ".join(f"{f}: {len(v)} título(s), {sum(v)} cap."
                     for f, v in grupos.items()) or "sin OVAs ni películas relacionadas"


def buscar_anime(carpeta):
    """Devuelve (título encontrado, capítulos emitidos) según AniList."""
    nombre = re.sub(r"[-_]s(\d+)$", r" season \1", carpeta)
    nombre = re.sub(r"season[- ]1$", "", nombre).replace("-", " ").strip()
    consulta = ("query($q:String){Media(search:$q,type:ANIME){"
                "title{romaji} episodes nextAiringEpisode{episode} coverImage{medium} "
                "relations{edges{node{type format episodes}}}}}")
    cuerpo = json.dumps({"query": consulta, "variables": {"q": nombre}}).encode()
    req = urllib.request.Request("https://graphql.anilist.co", cuerpo,
                                 {**UA, "Content-Type": "application/json"})
    for intento in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                m = json.load(r)["data"]["Media"]
            sig = m["nextAiringEpisode"]
            return (m["title"]["romaji"], sig["episode"] - 1 if sig else m["episodes"],
                    m["coverImage"]["medium"], extras(m))
        except urllib.error.HTTPError as e:
            if e.code != 429 or intento == 2:
                return ("(no encontrado)" if e.code == 404 else f"(error {e.code})"), None, None, ""
            time.sleep(65)  # límite de consultas
        except Exception as e:
            return f"(error: {type(e).__name__})", None, None, ""


FONDO, PANEL, TEXTO, ACENTO = "#180b12", "#2a1620", "#ffeceb", "#e23c46"
CELESTE, AMARILLO = "#7ff0f0", "#ffc05c"


def banner(raiz):
    """Cabecera con franjas diagonales, título y etiqueta."""
    c = tk.Canvas(raiz, height=110, bg=FONDO, highlightthickness=0)
    c.pack(fill="x")

    def dibujar(ev):
        c.delete("all")
        w, h = ev.width, ev.height
        x = int(w * 0.6)
        c.create_polygon(x, 0, w, 0, w, h, x - 50, h, fill="#8c2233", outline="")
        for i in range(x, w + h, 36):  # franjas
            c.create_line(i, 0, i - h, h, width=12, fill="#a42a3c")
        c.create_polygon(x - h - 60, 0, x, 0, x - 50, h, x - h - 60, h,
                         fill=FONDO, outline="")
        c.create_line(x, -2, x - 50, h + 2, width=4, fill=TEXTO)
        fuente = ("Segoe UI Black", 38)
        for dx, color, color2 in ((5, ACENTO, TEXTO), (0, TEXTO, ACENTO)):  # sombra
            t = c.create_text(20 + dx, 62 + dx, text="Anime", anchor="w",
                              font=fuente, fill=color)
            c.create_text(c.bbox(t)[2], 62 + dx, text="Links", anchor="w",
                          font=fuente, fill=color2)
        c.create_rectangle(23, 9, 133, 31, fill=TEXTO, outline="")
        c.create_rectangle(20, 6, 130, 28, fill=AMARILLO, outline="")
        c.create_text(75, 17, text="● revisor", fill=FONDO, font=("Consolas", 10, "bold"))

    c.bind("<Configure>", dibujar)


def ventana_falsa(raiz, titulo):
    """Panel con borde crema, sombra y barra de tres puntos."""
    sombra = tk.Frame(raiz, bg=CELESTE)
    marco = tk.Frame(sombra, bg=PANEL, highlightthickness=3,
                     highlightbackground=TEXTO)
    marco.pack(fill="both", expand=True, padx=(0, 7), pady=(0, 7))
    barra = tk.Frame(marco, bg=FONDO)
    barra.pack(fill="x")
    for color in (ACENTO, AMARILLO, "#6fe3a0"):
        tk.Label(barra, text="●", fg=color, bg=FONDO).pack(side="left", padx=(6, 0))
    tk.Label(barra, text=titulo, fg="#d9a9ae", bg=FONDO,
             font=("Consolas", 10)).pack(side="left", padx=12, pady=3)
    return sombra, marco


def estilo(raiz):
    raiz.configure(bg=FONDO)
    e = ttk.Style(raiz)
    e.theme_use("clam")
    e.configure(".", background=FONDO, foreground=TEXTO, fieldbackground=PANEL,
                bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL,
                troughcolor=FONDO, insertcolor=TEXTO, font=("Segoe UI", 10))
    e.configure("TButton", background=ACENTO, foreground="white", padding=(12, 6))
    e.map("TButton", background=[("active", "#f4555f")])
    e.configure("Celeste.TButton", background=CELESTE, foreground=FONDO,
                font=("Segoe UI", 10, "bold"))
    e.map("Celeste.TButton", background=[("active", "#b5fafa")])
    e.configure("TCombobox", arrowcolor=TEXTO, padding=4)
    e.map("TCombobox", fieldbackground=[("readonly", PANEL)],
          foreground=[("readonly", TEXTO)])
    e.configure("TEntry", padding=4)
    e.map("TCheckbutton", background=[("active", FONDO)])
    e.configure("TCheckbutton", indicatorbackground=PANEL, indicatorforeground=ACENTO)
    e.configure("Treeview", background=PANEL, fieldbackground=PANEL, rowheight=28)
    e.map("Treeview", background=[("selected", ACENTO)])
    e.configure("Treeview.Heading", background=FONDO, foreground="#d9a9ae",
                padding=6, font=("Segoe UI", 10, "bold"))
    e.map("Treeview.Heading", background=[("active", PANEL)])
    raiz.option_add("*TCombobox*Listbox.background", PANEL)
    raiz.option_add("*TCombobox*Listbox.foreground", TEXTO)
    raiz.option_add("*TCombobox*Listbox.selectBackground", ACENTO)


class App:
    def __init__(self, raiz):
        self.raiz, self.filas, self.cola = raiz, [], queue.Queue()
        self.pool, self.tanda = ThreadPoolExecutor(4), 0
        raiz.title("Revisor de enlaces")
        raiz.geometry("1200x700")
        estilo(raiz)

        banner(raiz)
        cabecera = ttk.Frame(raiz, padding=(6, 6, 6, 0))
        cabecera.pack(fill="x")
        self.portada = ttk.Label(cabecera)
        self.portada.pack(side="left")
        self.contador = ttk.Label(cabecera, font=("Segoe UI", 12, "bold"),
                                  text="Elige una serie o haz clic en una fila")
        self.contador.pack(side="left", padx=10)
        self.actual, self.fichas_cola = None, queue.Queue()
        self.buscador = ThreadPoolExecutor(1)

        barra = ttk.Frame(raiz, padding=6)
        barra.pack(fill="x")
        ttk.Button(barra, text="Elegir carpeta", command=self.cargar).pack(side="left")
        self.filtros = {}
        for clave, rotulo in (("idioma", "Idioma"), ("host", "Servidor"),
                              ("tipo", "Tipo"), ("serie", "Serie")):
            ttk.Label(barra, text=rotulo).pack(side="left", padx=(10, 3))
            c = ttk.Combobox(barra, values=["Todos"], state="readonly",
                             width=30 if clave == "serie" else 11)
            c.set("Todos")
            c.bind("<<ComboboxSelected>>", lambda e: self.pintar())
            if clave == "serie":
                c.bind("<<ComboboxSelected>>", lambda e, c=c: self.mostrar_ficha(c.get()), add="+")
            c.pack(side="left")
            self.filtros[clave] = c

        barra2 = ttk.Frame(raiz, padding=(6, 0))
        barra2.pack(fill="x")
        ttk.Label(barra2, text="Buscar").pack(side="left")
        self.texto = tk.StringVar()
        self.texto.trace_add("write", lambda *a: self.pintar())
        ttk.Entry(barra2, textvariable=self.texto, width=25).pack(side="left", padx=4)
        self.convertir = tk.BooleanVar()
        ttk.Checkbutton(barra2, text="Copiar embed como enlace normal",
                        variable=self.convertir).pack(side="left", padx=8)
        self.unico = tk.BooleanVar()
        ttk.Checkbutton(barra2, text="Un enlace por capítulo, preferir",
                        variable=self.unico, command=self.pintar).pack(side="left")
        self.preferido = ttk.Combobox(barra2, state="readonly", width=16)
        self.preferido.bind("<<ComboboxSelected>>", lambda e: self.pintar())
        self.preferido.pack(side="left", padx=4)
        ttk.Button(barra2, text="⤓ Copiar todo", style="Celeste.TButton",
                   command=self.copiar).pack(side="right")
        ttk.Button(barra2, text="Contar capítulos",
                   command=self.contar).pack(side="right", padx=6)
        ttk.Button(barra2, text="Copiar seleccionado",
                   command=self.copiar_marcado).pack(side="right", padx=6)
        self.estado = ttk.Label(barra2)
        self.estado.pack(side="right", padx=10)

        cols = ("serie", "nombre", "idioma", "host", "tipo", "url")
        sombra, marco = ventana_falsa(raiz, "AnimeLinks · tus enlaces")
        self.tabla = ttk.Treeview(marco, columns=cols, show="headings")
        for c, ancho in zip(cols, (170, 220, 60, 100, 60, 430)):
            self.tabla.heading(c, text=c.capitalize())
            self.tabla.column(c, width=ancho)
        barra_y = ttk.Scrollbar(marco, command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=barra_y.set)
        barra_y.pack(side="right", fill="y")
        self.tabla.pack(fill="both", expand=True)
        sombra.pack(fill="both", expand=True, padx=12, pady=10)
        self.tabla.bind("<<TreeviewSelect>>", lambda e: self.tabla.selection() and
                        self.mostrar_ficha(self.tabla.set(self.tabla.selection()[0], "serie")))
        self.tabla.bind("<Double-1>", lambda e: self.copiar_marcado(
            self.tabla.identify_row(e.y)))
        self.tabla.bind("<Control-c>", lambda e: self.copiar_marcado())
        self.revisar()

    def mostrar_ficha(self, serie):
        if serie in ("Todos", self.actual):
            return
        self.actual, self.datos, self.foto = serie, None, None
        self.portada["image"] = ""
        self.contador["text"] = f"{serie}: buscando..."

        def trabajar():
            if serie != self.actual:
                return
            datos, imagen = ficha(serie), None
            if datos[2] and Image:
                try:
                    req = urllib.request.Request(datos[2], headers=UA)
                    with urllib.request.urlopen(req, timeout=20) as r:
                        imagen = Image.open(r).convert("RGB")
                    imagen.thumbnail((60, 85))
                except Exception:
                    imagen = None
            self.fichas_cola.put((serie, datos, imagen))

        self.buscador.submit(trabajar)

    def contar_actual(self):
        if not self.actual or not self.datos:
            return
        titulo, total, _, otros = self.datos
        claves = [capitulo(f) for f in self.filas if f["serie"] == self.actual]
        tengo = len({k[1] for k in claves if k})
        self.contador["text"] = f"{titulo}\nCapítulos: {tengo} de {total or '?'}\n{otros}"

    def cargar(self):
        carpeta = filedialog.askdirectory()
        if not carpeta:
            return
        self.tanda += 1
        self.filas, vistos = [], set()
        self.actual = None
        self.portada["image"] = ""
        self.contador["text"] = "Elige una serie o haz clic en una fila"
        for txt in Path(carpeta).rglob("*.txt"):
            padre = next((d for d in (txt.parent, *txt.parent.parents)
                          if d.name.startswith("enlaces_")), txt.parent)
            serie = padre.name.replace("enlaces_", "")
            for url in re.findall(r"https?://[^\s\"'<>]+", leer(txt)):
                if url in vistos:
                    continue
                vistos.add(url)
                host = urllib.parse.urlparse(url).netloc.replace("www.", "")
                self.filas.append(dict(serie=serie, nombre="(buscando...)", idioma="?",
                                       host=host, url=url,
                                       tipo="Embed" if es_embed(url) else "Normal"))
        for clave, c in self.filtros.items():
            opciones = {f[clave] for f in self.filas}
            if clave == "idioma":
                opciones = {"SUB", "DUB", "?"}
            c["values"] = ["Todos"] + sorted(opciones)
            c.set("Todos")
        self.preferido["values"] = sorted({f["host"] for f in self.filas})
        self.preferido.set("")
        self.pendientes = len(self.filas)
        for f in self.filas:
            self.pool.submit(self.trabajo, f, self.tanda)
        self.pintar()

    def trabajo(self, fila, tanda):
        if tanda == self.tanda:
            self.cola.put((fila, obtener_nombre(fila["url"]) or "(sin nombre)", tanda))

    def revisar(self):
        cambios = False
        while not self.cola.empty():
            fila, nombre, tanda = self.cola.get()
            if tanda == self.tanda:
                fila["nombre"], fila["idioma"] = nombre, idioma(nombre)
                self.pendientes -= 1
                cambios = True
        if cambios:
            self.pintar()
            self.contar_actual()
        while not self.fichas_cola.empty():
            serie, datos, imagen = self.fichas_cola.get()
            if serie != self.actual:
                continue
            self.datos = datos
            if imagen:
                self.foto = ImageTk.PhotoImage(imagen)
                self.portada["image"] = self.foto
                self.raiz.iconphoto(False, self.foto)
            self.contar_actual()
        self.raiz.after(700, self.revisar)

    def visibles(self):
        busca = self.texto.get().lower()
        filas = [f for f in self.filas
                 if all(c.get() in ("Todos", f[k]) for k, c in self.filtros.items())
                 and busca in (f["nombre"] + f["url"]).lower()]
        if self.unico.get():
            filas = uno_por_capitulo(filas, self.preferido.get())
        return sorted(filas, key=orden)

    def pintar(self):
        pos = self.tabla.yview()[0]
        marcadas = self.tabla.selection()
        self.tabla.delete(*self.tabla.get_children())
        filas = self.visibles()
        self.tabla.tag_configure("par", background="#361d29")
        self.tabla.tag_configure("mal", foreground="#ff7b88")
        for i, f in enumerate(filas):
            marcas = ["par"] if i % 2 else []
            if f["nombre"].startswith("(") and f["nombre"] != "(buscando...)":
                marcas.append("mal")
            self.tabla.insert("", "end", values=[f[c] for c in self.tabla["columns"]],
                              tags=marcas, iid=f["url"])
        self.tabla.selection_set([u for u in marcadas if self.tabla.exists(u)])
        self.tabla.yview_moveto(pos)
        self.estado["text"] = (f"{len(filas)} mostrados de {len(self.filas)}, "
                               f"faltan {getattr(self, 'pendientes', 0)}")

    def contar(self):
        series = sorted({f["serie"] for f in self.filas})
        if not series:
            return
        ventana = tk.Toplevel(self.raiz)
        ventana.title("Capítulos por anime")
        ventana.geometry("900x500")
        cols = ("carpeta", "encontrado", "total", "tienes", "faltan")
        tabla = ttk.Treeview(ventana, columns=cols, show="headings")
        for c, ancho in zip(cols, (220, 260, 60, 60, 280)):
            tabla.heading(c, text=c.capitalize())
            tabla.column(c, width=ancho)
        tabla.pack(fill="both", expand=True)
        resultados = queue.Queue()

        def trabajar():
            for serie in series:
                resultados.put((serie, *ficha(serie)[:2]))
                time.sleep(2.1)

        def mostrar():
            if not ventana.winfo_exists():
                return
            while not resultados.empty():
                serie, titulo, total = resultados.get()
                claves = [capitulo(f) for f in self.filas if f["serie"] == serie]
                tengo = {k[1] for k in claves if k}
                faltan = "?"
                if total:
                    faltan = ", ".join(str(n) for n in range(1, total + 1)
                                       if n not in tengo) or "ninguno"
                tabla.insert("", "end", values=(serie, titulo, total or "?",
                                                len(tengo), faltan))
            ventana.after(700, mostrar)

        ThreadPoolExecutor(1).submit(trabajar)
        mostrar()

    def copiar_marcado(self, fila=None):
        urls = [fila] if fila else list(self.tabla.selection())
        if fila == "" or not urls:  # doble clic fuera de una fila o nada marcado
            return
        if self.convertir.get():
            urls = [normal(u) for u in urls]
        self.raiz.clipboard_clear()
        self.raiz.clipboard_append("\n".join(urls))
        self.estado["text"] = f"{len(urls)} enlace(s) copiado(s)"

    def copiar(self):
        urls = [normal(f["url"]) if self.convertir.get() else f["url"]
                for f in self.visibles()]
        self.raiz.clipboard_clear()
        self.raiz.clipboard_append("\n".join(urls))
        self.estado["text"] = f"{len(urls)} enlaces copiados"


if __name__ == "__main__":
    raiz = tk.Tk()
    App(raiz)
    raiz.mainloop()