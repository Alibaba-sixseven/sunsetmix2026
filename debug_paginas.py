"""
Debug: testa paginação do catálogo de animes.
Roda SEM headless, sessão persistida.
"""
import time
from playwright.sync_api import sync_playwright

BASE_URL      = "https://animesbr.lat"
USER_DATA_DIR = "./playwright_session"

def extrair_links(page):
    try:
        hrefs = page.eval_on_selector_all(
            "a[href]", "els => els.map(e => e.href)"
        )
        return set(
            h for h in hrefs
            if "/animes/" in h
            and BASE_URL in h
            and "/episodio" not in h
            and not h.rstrip("/").endswith("/animes")
        )
    except:
        return set()

with sync_playwright() as p:
    browser = p.chromium.launch_persistent_context(
        user_data_dir=USER_DATA_DIR,
        headless=False,
        viewport={"width": 1200, "height": 800},
    )
    page = browser.pages[0] if browser.pages else browser.new_page()

    todos_links = set()

    # Testa ?page=N (mais comum em sites modernos)
    print("\n=== Testando ?page=N ===")
    for pag in range(1, 6):
        url = f"{BASE_URL}/animes?page={pag}"
        page.goto(url, wait_until="domcontentloaded", timeout=15000)
        time.sleep(1.5)
        links = extrair_links(page)
        novos = links - todos_links
        todos_links.update(links)
        print(f"  page={pag}: {len(links)} links | {len(novos)} novos | acumulado={len(todos_links)}")
        if novos:
            print(f"    Exemplos novos: {list(novos)[:3]}")
        else:
            print(f"    ⚠ Nenhum novo! Mesmos links da página anterior.")
            if pag > 1:
                print("    → Paginação não funciona por URL neste formato.")
                break

    # Testa ?pagina=N
    print("\n=== Testando ?pagina=N ===")
    todos2 = set()
    for pag in range(1, 4):
        url = f"{BASE_URL}/animes?pagina={pag}"
        page.goto(url, wait_until="domcontentloaded", timeout=15000)
        time.sleep(1.5)
        links = extrair_links(page)
        novos = links - todos2
        todos2.update(links)
        print(f"  pagina={pag}: {len(links)} links | {len(novos)} novos")

    # Verifica o HTML da página de catálogo
    print("\n=== Estrutura HTML ===")
    page.goto(f"{BASE_URL}/animes", wait_until="domcontentloaded")
    time.sleep(2)

    # Testa diferentes seletores
    seletores = [
        "a.anime-card", ".grid a", ".card a", "article a",
        ".anime-list a", ".catalog a", ".items a",
        "div[class*='anime'] a", "div[class*='card'] a",
        "div[class*='grid'] a", "div[class*='list'] a",
        "a[href*='/animes/']",
    ]
    for sel in seletores:
        try:
            count = page.eval_on_selector_all(sel, "els => els.length")
            if count > 0:
                ex = page.eval_on_selector_all(sel, "els => els.slice(0,2).map(e => e.href || e.className)")
                print(f"  '{sel}': {count} elementos | ex: {ex}")
        except:
            pass

    # Procura elementos de paginação
    print("\n=== Paginação HTML ===")
    pag_seletores = [
        "a:has-text('Próxima')", "a:has-text('Next')", "[rel='next']",
        ".pagination", "nav[aria-label*='pagination']", ".pages",
        "button:has-text('Próxima')", "[class*='pagina']",
    ]
    for sel in pag_seletores:
        try:
            el = page.locator(sel).first
            if el.is_visible(timeout=500):
                href = page.eval_on_selector(sel, "el => el.href || el.textContent")
                print(f"  ENCONTRADO '{sel}': {href}")
        except:
            pass

    # Pega o HTML bruto da paginação para análise
    print("\n=== HTML do rodapé (últimos 2000 chars) ===")
    try:
        html = page.content()
        # Procura por padrões de paginação no HTML
        import re
        matches = re.findall(r'href="[^"]*(?:page|pagina|pag)[^"]*"', html)
        for m in matches[:10]:
            print(f"  {m}")
    except:
        pass

    input("\nPressione ENTER para fechar...")
    browser.close()
