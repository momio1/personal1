import os
import re
from urllib.parse import urlparse
import requests
id = input("url anime: ")
base_url = f"{id}"
headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# Extraer un nombre base de la URL para usarlo en la carpeta (ej. el slug o dominio)
parsed_base = urlparse(id)
# Tomamos la última parte significativa de la ruta o el dominio como nombre por defecto
path_parts = [p for p in parsed_base.path.split('/') if p]
nombre_sugerido = path_parts[-1] if path_parts else parsed_base.netloc
# Limpiamos caracteres prohibidos para nombres de carpetas en Windows/Linux
nombre_anime = re.sub(r'[\\/*?:"<>|]', "", nombre_sugerido) or "anime_descarga"

episodio = 1
enlaces_por_servidor = {}

print(f"\nIniciando proceso para: {nombre_anime}")
print("Extrayendo y clasificando por servidor (sin comprobar enlaces)...\n")

def identificar_servidor(url):
    url_lower = url.lower()
    if "mega" in url_lower:
        return "mega"
    elif "voex" in url_lower:
        return "voex"
    elif "mediafire" in url_lower:
        return "mediafire"
    elif "drive" in url_lower or "google" in url_lower:
        return "gdrive"
    elif "streamwish" in url_lower or "wish" in url_lower:
        return "streamwish"
    elif "dood" in url_lower:
        return "doodstream"
    elif "filelions" in url_lower or "lions" in url_lower:
        return "filelions"
    elif "uqload" in url_lower:
        return "uqload"
    elif "mixdrop" in url_lower:
        return "mixdrop"
    else:
        parsed = urlparse(url)
        parts = parsed.netloc.split('.')
        if len(parts) >= 2:
            return parts[-2]
        return parsed.netloc or "otros"

while True:
    url = f"{base_url}{episodio}"
    try:
        respuesta = requests.get(url, headers=headers)
        if respuesta.status_code != 200:
            break
            
        html_content = respuesta.text
        
        enlaces_encontrados = re.findall(r'url:"([^"]+)"', html_content)
        enlaces_filtrados = [
            e for e in enlaces_encontrados 
            if not any(x in e for x in ["googletagmanager", "discord", "animeav1.com/media", "player.zilla", "uns.bio"])
        ]
        
        if not enlaces_filtrados:
            print(f"Capítulo {episodio}: No se encontraron enlaces.")
            episodio += 1
            continue

        print(f"--- Capítulo {episodio} --- ({len(enlaces_filtrados)} enlaces encontrados)")
        
        for enlace in enlaces_filtrados:
            print(f"  [+] Agregado: {enlace}")
            servidor = identificar_servidor(enlace)
            if servidor not in enlaces_por_servidor:
                enlaces_por_servidor[servidor] = []
            enlaces_por_servidor[servidor].append(enlace)

        episodio += 1
        
    except Exception as e:
        print(f"Ocurrió un error en el capítulo {episodio}: {e}")
        break

if enlaces_por_servidor:
    # Creamos la carpeta usando el nombre extraído del anime
    nombre_carpeta = f"enlaces_{nombre_anime}"
    os.makedirs(nombre_carpeta, exist_ok=True)
    
    print(f"\n¡Proceso Finalizado! Creando la carpeta '{nombre_carpeta}' con los archivos por servidor:")
    for servidor, enlaces in enlaces_por_servidor.items():
        nombre_archivo = os.path.join(nombre_carpeta, f"enlaces_{servidor}.txt")
        with open(nombre_archivo, "w", encoding="utf-8") as f:
            for enlace in enlaces:
                f.write(enlace + "\n")
        print(f"  -> Archivo guardado: '{nombre_archivo}' con {len(enlaces)} enlace(s).")
    print(f"\nPuedes abrir la carpeta '{nombre_carpeta}' y arrastrar los .txt directamente a JDownloader.")
else:
    print("\n¡Proceso Finalizado! No se encontraron enlaces para guardar.")