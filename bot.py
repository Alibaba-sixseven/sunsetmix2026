import time
import random
import os
import re
import json
import sys
from datetime import datetime, timedelta
from playwright.sync_api import sync_playwright

BASE_URL        = "https://animesbr.lat"
USER_DATA_DIR   = "./playwright_session"
COMENTARIOS_FILE= "comentarios.txt"
DB_FILE         = "farm.db"    # SQLite — animes, episódios e visitados
CACHE_HORAS     = 24           # Recoleta do site após 24h
PAGINAS_CATALOG = 30

# ── ANSI ──────────────────────────────────────────────────
R  = "\033[0m"
VD = "\033[92m"
AM = "\033[93m"
AZ = "\033[94m"
CI = "\033[96m"
BR = "\033[97m"
CZ = "\033[90m"
N  = "\033[1m"
def c(t, cor): return f"{cor}{t}{R}"

# ── UTILITÁRIOS ───────────────────────────────────────────
def load_comentarios():
    if os.path.exists(COMENTARIOS_FILE):
        with open(COMENTARIOS_FILE, "r", encoding="utf-8") as f:
            return [l.strip() for l in f if l.strip()]
    return [
        "Muito bom!", "Gostei do episódio!", "Recomendo!",
        "Excelente!", "Top demais!", "Adorei esse anime.",
        "Incrível episódio!", "Melhor cena da temporada!",
        "Vale muito a pena assistir!", "Que final épico!",
        "Obra prima!", "Simplesmente perfeito.",
        "Ansioso para o próximo!", "Que animação incrível!",
        "Emocionante demais!", "Melhor anime do ano!"
    ]

# ── BANCO DE DADOS SQLite ────────────────────────────
import sqlite3

def get_conn():
    conn = sqlite3.connect(DB_FILE)
    conn.execute("PRAGMA journal_mode=WAL")   # Escrita rápida
    conn.execute("""
        CREATE TABLE IF NOT EXISTS animes (
            url       TEXT PRIMARY KEY,
            coletado  TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS episodios (
            url       TEXT PRIMARY KEY,
            anime_url TEXT NOT NULL,
            visitado  INTEGER DEFAULT 0,
            visitado_em TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ep_anime ON episodios(anime_url)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ep_vis   ON episodios(visitado)")
    conn.commit()
    return conn

def db_cache_valido():
    """Retorna (True, idade_h) se o cache ainda é válido."""
    if not os.path.exists(DB_FILE):
        return False, None
    conn = get_conn()
    row = conn.execute("SELECT MIN(coletado) FROM animes").fetchone()
    conn.close()
    if not row or not row[0]:
        return False, None
    salvo = datetime.fromisoformat(row[0])
    idade_h = (datetime.now() - salvo).total_seconds() / 3600
    return idade_h <= CACHE_HORAS, idade_h

def db_salvar_animes(mapa_anime_eps):
    """Persiste animes e episódios no SQLite."""
    agora = datetime.now().isoformat()
    conn  = get_conn()
    for anime_url, eps in mapa_anime_eps.items():
        conn.execute("INSERT OR IGNORE INTO animes(url, coletado) VALUES(?,?)",
                     (anime_url, agora))
        for ep in eps:
            conn.execute(
                "INSERT OR IGNORE INTO episodios(url, anime_url) VALUES(?,?)",
                (ep, anime_url)
            )
    conn.commit()
    conn.close()
    total_eps = sum(len(v) for v in mapa_anime_eps.values())
    print(f"   {c(f'💾 SQLite: {len(mapa_anime_eps)} animes | {total_eps} eps salvos', CI)}")

def db_load_mapa():
    """Carrega {anime_url: [ep_url]} do SQLite."""
    if not os.path.exists(DB_FILE):
        return {}
    conn = get_conn()
    rows = conn.execute("SELECT anime_url, url FROM episodios ORDER BY anime_url").fetchall()
    conn.close()
    mapa = {}
    for anime_url, ep_url in rows:
        mapa.setdefault(anime_url, []).append(ep_url)
    return mapa

def db_ja_visitado(ep_url):
    """Verifica se episódio já foi visitado. O(log n) via índice."""
    if not os.path.exists(DB_FILE):
        return False
    conn = get_conn()
    r = conn.execute("SELECT 1 FROM episodios WHERE url=? AND visitado=1", (ep_url,)).fetchone()
    conn.close()
    return r is not None

def db_marcar_visitado(ep_url):
    """Marca episódio como visitado no SQLite."""
    conn = get_conn()
    conn.execute(
        "UPDATE episodios SET visitado=1, visitado_em=? WHERE url=?",
        (datetime.now().isoformat(), ep_url)
    )
    conn.commit()
    conn.close()

def db_total_visitados():
    if not os.path.exists(DB_FILE): return 0
    conn = get_conn()
    r = conn.execute("SELECT COUNT(*) FROM episodios WHERE visitado=1").fetchone()
    conn.close()
    return r[0] if r else 0

# Migra visitados.txt legado para SQLite (roda 1x)
def _migrar_visitados_txt():
    txt = "visitados.txt"
    if not os.path.exists(txt): return
    with open(txt) as f:
        urls = [l.strip() for l in f if l.strip()]
    if not urls: return
    conn = get_conn()
    for u in urls:
        conn.execute(
            "INSERT OR IGNORE INTO episodios(url, anime_url, visitado, visitado_em) "
            "VALUES(?, '', 1, ?)",
            (u, datetime.now().isoformat())
        )
    conn.commit()
    conn.close()
    os.rename(txt, txt + ".migrado")
    print(f"   {c(f'Migrados {len(urls)} registros de visitados.txt → SQLite', CI)}")

def get_points(page):
    try:
        txt = page.inner_text("body", timeout=2000)
        m = re.search(r"Saldo\s+(\d+)\s+pts", txt)
        if m: return int(m.group(1))
    except: pass
    return None

def nav(page, url, rapido=False):
    try:
        modo = "commit" if rapido else "domcontentloaded"
        page.goto(url, timeout=15000, wait_until=modo)
        if not rapido:
            time.sleep(0.5)
    except: pass

def js_click(page, locator):
    """Clica via JS, bypassa qualquer overlay que bloqueie o click normal."""
    try:
        el = locator.element_handle(timeout=2000)
        if el:
            page.evaluate("el => el.click()", el)
            return True
    except: pass
    return False

# ── COLETA DE PÁGINAS DE ANIME ────────────────────────────
def _extrair_anime_links(page):
    try:
        links = page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
        return set(
            l for l in links
            if "/animes/" in l and BASE_URL in l
            and not l.rstrip("/").endswith("/animes")
            and "/episodio" not in l
        )
    except: return set()

def coletar_anime_pages(page):
    todos = set()
    formatos = [
        lambda p: f"{BASE_URL}/animes?page={p}",       # formato correto do site
        lambda p: f"{BASE_URL}/animes?pagina={p}",     # fallback
        lambda p: f"{BASE_URL}/animes/page/{p}",
    ]
    print(f"\n{c('📡 Detectando paginação do catálogo...', AZ)}")
    fmt_ok = None
    for fmt in formatos:
        nav(page, fmt(1))
        try: page.wait_for_selector("a[href*='/animes/']", timeout=5000)
        except: pass
        links = _extrair_anime_links(page)
        qtd_str = c(str(len(links))+" links", VD if links else CZ)
        print(f"   {fmt(1).split(BASE_URL)[-1]}: {qtd_str}")
        if links:
            fmt_ok = fmt
            todos.update(links)
            # Tenta "próxima página" via botão para pegar mais
            _varrer_paginas_via_botao(page, todos)
            print(f"   {c('✅ Formato encontrado!', VD)}")
            break

    if fmt_ok:
        sem_novos = 0
        for pag in range(2, PAGINAS_CATALOG + 1):
            nav(page, fmt_ok(pag))
            try: page.wait_for_selector("a[href*='/animes/']", timeout=4000)
            except: pass
            novos = _extrair_anime_links(page)
            antes = len(todos)
            todos.update(novos)
            ganho = len(todos) - antes
            if ganho == 0:
                sem_novos += 1
                if sem_novos >= 5:   # 5 páginas sem novos antes de parar
                    print(f"   {c(f'Pág {pag}: sem novos por 5x, parando.', CZ)}")
                    break
            else:
                sem_novos = 0
                print(f"   Pág {pag:>3}: {c(f'+{ganho}', VD)} | Total: {c(str(len(todos)), AM)}")
    else:
        nav(page, BASE_URL)
        try: page.wait_for_selector("a[href*='/animes/']", timeout=5000)
        except: pass
        todos.update(_extrair_anime_links(page))

    # Seções extras
    for url_extra in [f"{BASE_URL}/explorar", f"{BASE_URL}/agenda", f"{BASE_URL}/lancamentos"]:
        nav(page, url_extra)
        try: page.wait_for_selector("a[href*='/animes/']", timeout=3000)
        except: pass
        antes = len(todos)
        todos.update(_extrair_anime_links(page))
        ganho = len(todos) - antes
        if ganho > 0:
            secao = url_extra.split("/")[-1]
            print(f"   {c(f'Seção {secao}: +{ganho}', CI)}")

    return list(todos)

def _varrer_paginas_via_botao(page, todos):
    """Tenta clicar em botão 'Próxima Página' para descobrir mais animes."""
    for _ in range(30):
        try:
            btn = page.locator(
                "a:has-text('Próxima'), a:has-text('Next'), "
                "button:has-text('Próxima'), [aria-label='Next page'], "
                "[rel='next']"
            ).first
            if not btn.is_visible(timeout=1000):
                break
            btn.click()
            time.sleep(0.5)
            novos = _extrair_anime_links(page)
            antes = len(todos)
            todos.update(novos)
            ganho = len(todos) - antes
            if ganho > 0:
                print(f"   {c(f'  → botão próxima: +{ganho} novos animes', CI)}")
            else:
                break
        except: break

# ── COLETA DE EPISÓDIOS DE UM ANIME ───────────────────────
def _extrair_ep_links(page):
    try:
        links = page.eval_on_selector_all("a[href*='/episodio']", "els => els.map(e => e.href)")
        return set(l for l in links if BASE_URL in l)
    except: return set()

def coletar_todos_episodios(page, anime_url):
    episodios = set()
    nav(page, anime_url)
    try: page.wait_for_selector("a[href*='/episodio']", timeout=5000)
    except: pass
    episodios.update(_extrair_ep_links(page))

    # Tenta paginação de episódios
    for pag in range(2, 100):
        url_ep = f"{anime_url}/episodios?pagina={pag}"
        nav(page, url_ep)
        try: page.wait_for_selector("a[href*='/episodio']", timeout=3000)
        except: break
        novos = _extrair_ep_links(page)
        if not novos: break
        antes = len(episodios)
        episodios.update(novos)
        if len(episodios) == antes: break

    # Também tenta clicar em botão "próxima" na lista de episódios
    nav(page, anime_url)
    try: page.wait_for_selector("a[href*='/episodio']", timeout=3000)
    except: pass
    for _ in range(50):
        try:
            btn = page.locator(
                "a:has-text('Próxima'), a:has-text('Next'), button:has-text('Próxima'), [rel='next']"
            ).first
            if not btn.is_visible(timeout=800):
                break
            btn.click()
            time.sleep(0.4)
            episodios.update(_extrair_ep_links(page))
        except: break

    return list(episodios)

# ── AÇÕES DE FARM ─────────────────────────────────────────
def marcar_assistido(page, anime_url):
    """Clica em 'Marcar como assistido' na página do anime. Retorna pts ganhos."""
    nav(page, anime_url)
    try:
        btn = page.locator(
            "button:has-text('Marcar como assistido'), "
            "button:has-text('Marcar Assistido'), "
            "button:has-text('Assistido')"
        ).first
        if btn.is_visible(timeout=3000):
            js_click(page, btn)
            time.sleep(0.3)
            return 2
    except: pass
    return 0

def favoritar_anime(page, anime_url):
    """Visita página do anime e tenta favoritar. Retorna pts ganhos."""
    nav(page, anime_url)
    try:
        fav = page.locator(
            "button:has-text('Favorito'), button:has-text('Favoritos'), "
            "i.fa-heart, [aria-label*='avorit']"
        ).first
        if fav.is_visible(timeout=2000):
            js_click(page, fav)
            time.sleep(0.2)
            return 2
    except: pass
    return 0

def comentar_episodio(page, ep_url, comentarios):
    """Visita episódio e tenta comentar com JS click. Retorna pts ganhos."""
    nav(page, ep_url)
    try:
        page.wait_for_selector("textarea", timeout=3000)
        box = page.locator("textarea").first
        if not box.is_visible(timeout=2000):
            return 0
        texto = random.choice(comentarios)
        box.fill(texto)
        time.sleep(0.2)
        btn = page.locator(
            "button:has-text('Comentar'), button:has-text('Publicar'), button:has-text('Enviar')"
        ).first
        if js_click(page, btn):
            time.sleep(0.3)
            return 6
    except: pass
    return 0

# ── MAIN ──────────────────────────────────────────────────
def run_bot():
    comentarios = load_comentarios()
    _migrar_visitados_txt()   # migra visitados.txt legado (roda 1x)

    print(c("="*62, AZ))
    print(c("  🤖  AnimesBR Farm Bot — Modo Total (Eps + Fav + Comment)", N+AZ))
    print(c("="*62, AZ))

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            user_data_dir=USER_DATA_DIR,
            headless=False,
            viewport={"width": 1200, "height": 700},
            args=["--disable-blink-features=AutomationControlled"]
        )
        page = browser.pages[0] if browser.pages else browser.new_page()
        nav(page, BASE_URL)

        print(f"\n{c('─'*62, CZ)}")
        print(f" {c('FAÇA LOGIN NO NAVEGADOR', N)}")
        print(f" Resolva Cloudflare se aparecer. Depois volte aqui.")
        print(f"{c('─'*62, CZ)}")
        input(f"\n  {c('▶ ENTER quando estiver logado...', AM)}")

        print(f"\n{c('🔍 Capturando pontos iniciais...', AZ)}")
        pontos_iniciais = get_points(page) or 0
        print(f"   {c(f'✅ Saldo inicial: {pontos_iniciais} pts', AM+N)}")

        total_vis = db_total_visitados()
        if total_vis:
            print(f"   {c(f'ℹ  {total_vis} episódios já visitados serão pulados.', CI)}")

        # ── Cache SQLite de animes/episódios ──────────────
        forcar_refresh = "--refresh" in sys.argv
        cache_ok, idade_h = db_cache_valido()

        if cache_ok and not forcar_refresh:
            mapa_anime_eps = db_load_mapa()
            idade_str = f"{idade_h:.1f}h"
            print(f"\n{c(f'💾 Cache SQLite: {len(mapa_anime_eps)} animes ({idade_str} atrás)', CI+N)}")
            print(f"   {c('Use --refresh para forçar nova coleta do site.', CZ)}")
        else:
            if forcar_refresh:
                print(f"\n{c('[--refresh] Ignorando cache, coletando do site...', AM)}")
            elif idade_h is not None:
                print(f"\n{c(f'Cache expirado ({idade_h:.0f}h), coletando do site...', AM)}")

            anime_pages = coletar_anime_pages(page)
            print(f"\n{c(f'✅ {len(anime_pages)} animes encontrados!', VD+N)}")

            print(f"\n{c('='*62, AZ)}")
            print(c("  📦  COLETANDO EPISÓDIOS DE CADA ANIME", N+AZ))
            print(c("="*62, AZ))

            mapa_anime_eps = {}
            for i, anime_url in enumerate(anime_pages, 1):
                nome = anime_url.split("/animes/")[-1].replace("-", " ").title()
                eps  = coletar_todos_episodios(page, anime_url)
                mapa_anime_eps[anime_url] = eps
                novos = sum(1 for e in eps if not db_ja_visitado(e))
                print(f"  [{i:>3}/{len(anime_pages)}] {c(nome[:40], BR)}: "
                      f"{c(str(len(eps))+' eps', VD)} "
                      f"({c(str(novos)+' novos', AM)}, {c(str(len(eps)-novos)+' pulados', CZ)})")

            db_salvar_animes(mapa_anime_eps)

        total_eps_novos = sum(
            1 for eps in mapa_anime_eps.values() for e in eps if not db_ja_visitado(e)
        )
        pts_pot = total_eps_novos * 9
        print(f"\n{c('='*62, VD)}")
        print(f"  Episódios novos : {c(str(total_eps_novos), AM+N)}")
        print(f"  Potencial máx   : {c(f'+{pts_pot} pts', VD+N)} (assistir+comentar+fav)")
        print(c("="*62, VD))


        # ── FARM ──────────────────────────────────────────
        print(f"\n{c('='*62, AZ)}")
        print(c("  🚀  INICIANDO FARM", N+AZ))
        print(c("="*62, AZ))

        total_ganho = 0
        ep_count    = 0

        for anime_url, eps in mapa_anime_eps.items():
            nome = anime_url.split("/animes/")[-1].replace("-", " ").title()

            # Vai para a página do anime e executa ações de uma vez só
            nav(page, anime_url)
            try: page.wait_for_selector("button", timeout=3000)
            except: pass

            # Favoritar (+2 pts)
            pts_fav = 0
            try:
                fav = page.locator(
                    "button:has-text('Favoritar'), button:has-text('Favorito'), "
                    "i.fa-heart, [aria-label*='avorit']"
                ).first
                if fav.is_visible(timeout=1000):
                    js_click(page, fav)
                    pts_fav = 2
                    time.sleep(0.2)
            except: pass

            # Marcar como assistido (+2 pts)
            pts_watch = 0
            try:
                btn_asst = page.locator(
                    "button:has-text('Marcar como assistido'), "
                    "button:has-text('Marcar Assistido')"
                ).first
                if btn_asst.is_visible(timeout=1000):
                    js_click(page, btn_asst)
                    pts_watch = 2
                    time.sleep(0.2)
            except: pass

            total_ganho += pts_fav + pts_watch
            acoes = []
            if pts_fav:   acoes.append(c('♥ Fav+2', VD))
            if pts_watch: acoes.append(c('✓ Asst+2', CI))
            acoes_str = " | ".join(acoes) if acoes else c('sem ações', CZ)
            print(f"\n  🎌 {c(nome[:42], BR+N)} — {acoes_str}")

            # Processar cada episódio (pula já visitados via SQLite)
            eps_novos = [e for e in eps if not db_ja_visitado(e)]
            for ep_url in eps_novos:
                ep_count += 1
                nome_ep = ep_url.split("/episodio")[-1].replace("-", " ").replace("/", " ").strip()[:40]

                # Assistir (+3 pts) — rápido
                nav(page, ep_url, rapido=True)
                total_ganho += 3
                db_marcar_visitado(ep_url)   # persiste no SQLite

                # Comentar (+6 pts) — com JS click
                pts_com = comentar_episodio(page, ep_url, comentarios)
                total_ganho += pts_com

                estimado = pontos_iniciais + total_ganho
                com_str  = c(f"💬+{pts_com}", VD) if pts_com else c("sem comentário", CZ)
                print(f"    [{ep_count:>4}] {c(nome_ep, CZ)} | "
                      f"{c('▶+3', VD)} | {com_str} | "
                      f"{c(f'Saldo: {estimado} pts', AM+N)}")

        # ── RESUMO FINAL ──────────────────────────────────
        print(f"\n{c('='*62, AZ)}")
        print(f"  {c('🏆  FARM FINALIZADO COM SUCESSO!', N+VD)}")
        print(f"  Pontos iniciais : {c(f'{pontos_iniciais} pts', AM)}")
        print(f"  Pontos ganhos   : {c(f'+{total_ganho} pts', VD+N)}")
        print(f"  Saldo estimado  : {c(f'{pontos_iniciais + total_ganho} pts', AM+N)}")
        print(f"  Episódios feitos: {c(str(ep_count), BR)}")
        print(c("="*62, AZ))
        print(f"\n  {c('Na próxima execução, os episódios já vistos serão pulados!', CI)}")

        input(f"\n  {c('Pressione ENTER para fechar...', CZ)}")
        try: browser.close()
        except: pass

if __name__ == "__main__":
    run_bot()
