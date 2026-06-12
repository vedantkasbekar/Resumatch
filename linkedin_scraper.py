"""
linkedin_scraper.py
-------------------
Scrapes and searches LinkedIn company data using:
  1. LinkedIn internal search/typeahead API for fuzzy suggestions
  2. LinkedIn public company pages (JSON-LD + meta + regex) for rich details
  3. DuckDuckGo as final fallback to resolve the correct slug

Features:
  - Case-insensitive / fuzzy matching  ("autonex ai" == "Autonex AI")
  - suggest_companies()  -> instant autocomplete suggestions
  - scrape_company()     -> full profile: name, logo, about, employees,
                            location, founded, industry, website,
                            specialties, followers, funding, social links

Dependencies:
    pip install requests beautifulsoup4 lxml
"""

import re
import json
import time
import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Shared session & headers
# ---------------------------------------------------------------------------
_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Referer":         "https://www.google.com/",
})

REQUEST_TIMEOUT  = 10
SUGGEST_TIMEOUT  = 5
RATE_LIMIT_SLEEP = 0.8


# ---------------------------------------------------------------------------
# Normalisation helpers
# ---------------------------------------------------------------------------
def _normalise(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r'[^\w\s]', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def _name_to_slug(name: str) -> str:
    slug = name.lower().strip()
    slug = re.sub(r'[^a-z0-9\s\-]', '', slug)
    slug = re.sub(r'[\s]+', '-', slug)
    slug = re.sub(r'-+', '-', slug)
    return slug.strip('-')


# ---------------------------------------------------------------------------
# 1. Autocomplete suggestions
# ---------------------------------------------------------------------------
def suggest_companies(query: str, limit: int = 8):
    if not query or len(query.strip()) < 2:
        return []
    query = query.strip()
    results = (
        _suggest_via_voyager(query, limit)
        or _suggest_via_linkedin_search(query, limit)
        or _suggest_via_ddg(query, limit)
    )
    return results[:limit]


def _suggest_via_voyager(query: str, limit: int):
    url = "https://www.linkedin.com/voyager/api/typeahead/hitsV2"
    params = {
        "keywords": query, "origin": "OTHER",
        "q": "type", "type": "COMPANY",
        "useCase": "TYPEAHEAD_COMPANY", "count": limit,
    }
    headers = {
        **dict(_SESSION.headers),
        "Accept": "application/vnd.linkedin.normalized+json+2.1",
        "x-li-lang": "en_US",
        "x-restli-protocol-version": "2.0.0",
        "csrf-token": "ajax:0000000000000000000",
    }
    try:
        resp = _SESSION.get(url, params=params, headers=headers, timeout=SUGGEST_TIMEOUT)
        if resp.status_code != 200:
            return []
        data = resp.json()
        hits = (data.get("data") or {}).get("elements") or []
        out = []
        for hit in hits:
            text_obj = hit.get("text") or {}
            name = text_obj.get("text", "").strip()
            attrs = (text_obj.get("attributes") or [{}])
            mini = (attrs[0] if attrs else {}).get("miniCompany") or {}
            slug = mini.get("universalName") or _name_to_slug(name)
            logo_obj = (mini.get("logoV2") or {}).get("com.linkedin.common.VectorImage") or {}
            root = logo_obj.get("rootUrl", "")
            artifacts = logo_obj.get("artifacts") or []
            logo = ""
            if artifacts:
                best = max(artifacts, key=lambda a: a.get("width", 0))
                logo = root + best.get("fileIdentifyingUrlPathSegment", "")
            if name:
                out.append({"name": name, "slug": slug,
                            "url": f"https://www.linkedin.com/company/{slug}/",
                            "logo": logo, "tagline": ""})
        return out
    except Exception as e:
        print(f"[voyager] {e}")
        return []


def _suggest_via_linkedin_search(query: str, limit: int):
    try:
        resp = _SESSION.get(
            "https://www.linkedin.com/search/results/companies/",
            params={"keywords": query}, timeout=SUGGEST_TIMEOUT
        )
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "lxml")
        out = []
        for li in soup.select("li.reusable-search__result-container")[:limit]:
            a = li.find("a", href=re.compile(r"/company/"))
            if not a:
                continue
            m = re.search(r'/company/([\w\-]+)', a.get("href", ""))
            if not m:
                continue
            slug = m.group(1)
            span = a.find("span", attrs={"aria-hidden": "true"})
            name = span.get_text(strip=True) if span else slug.replace("-", " ").title()
            img  = li.find("img")
            logo = img.get("src") if img else ""
            out.append({"name": name, "slug": slug,
                        "url": f"https://www.linkedin.com/company/{slug}/",
                        "logo": logo or "", "tagline": ""})
        return out
    except Exception as e:
        print(f"[li_search] {e}")
        return []


def _suggest_via_ddg(query: str, limit: int):
    try:
        resp = _SESSION.post(
            "https://html.duckduckgo.com/html/",
            data={"q": f"site:linkedin.com/company {query}", "kl": "us-en"},
            timeout=SUGGEST_TIMEOUT,
        )
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "lxml")
        seen, out = set(), []
        for a in soup.find_all("a", href=True):
            m = re.search(r'linkedin\.com/company/([\w\-]+)', a["href"])
            if not m:
                continue
            slug = m.group(1)
            if slug in seen:
                continue
            seen.add(slug)
            name = slug.replace("-", " ").title()
            out.append({"name": name, "slug": slug,
                        "url": f"https://www.linkedin.com/company/{slug}/",
                        "logo": "", "tagline": ""})
            if len(out) >= limit:
                break
        return out
    except Exception as e:
        print(f"[ddg_suggest] {e}")
        return []


# ---------------------------------------------------------------------------
# 2. Full scrape
# ---------------------------------------------------------------------------
def scrape_company(company_name: str) -> dict:
    if not company_name or not company_name.strip():
        return _error_result("Company name cannot be empty.", "")

    company_name = company_name.strip()
    norm_input   = _normalise(company_name)
    slug         = _name_to_slug(company_name)
    primary_url  = f"https://www.linkedin.com/company/{slug}/"

    print(f"[scrape] Trying: {primary_url}")
    soup = _fetch_page(primary_url)

    if soup is None or _is_empty_wall(soup):
        print("[scrape] Primary failed → suggestions")
        suggestions = suggest_companies(company_name, limit=10)
        if not suggestions:
            suggestions = _suggest_via_ddg(company_name, limit=5)

        best = _pick_best(norm_input, suggestions)
        if best and best != slug:
            candidate = f"https://www.linkedin.com/company/{best}/"
            print(f"[scrape] Resolved slug: {best}")
            new_soup = _fetch_page(candidate)
            if new_soup:
                soup        = new_soup
                primary_url = candidate

    if soup is None:
        return _error_result(
            f"Could not fetch LinkedIn data for '{company_name}'. "
            "LinkedIn may be rate-limiting. Try again in a moment.",
            company_name,
        )

    return _parse_full_page(soup, company_name, primary_url)


def _pick_best(norm_input, suggestions):
    if not suggestions:
        return None
    for s in suggestions:
        if _normalise(s["name"]) == norm_input:
            return s["slug"]
    for s in suggestions:
        if _normalise(s["name"]).startswith(norm_input[:6]):
            return s["slug"]
    for s in suggestions:
        if norm_input[:4] in _normalise(s["name"]):
            return s["slug"]
    return suggestions[0]["slug"]


def _fetch_page(url):
    try:
        time.sleep(RATE_LIMIT_SLEEP)
        resp = _SESSION.get(url, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 200:
            return BeautifulSoup(resp.text, "lxml")
        print(f"[fetch] HTTP {resp.status_code}")
        return None
    except Exception as e:
        print(f"[fetch] {e}")
        return None


def _is_empty_wall(soup):
    text = soup.get_text(" ").lower()
    is_wall = any(p in text for p in ("sign in to continue", "join now", "authwall"))
    has_data = bool(soup.find("meta", property="og:title") or
                    soup.find("script", type="application/ld+json"))
    return is_wall and not has_data


def _meta(soup, prop):
    tag = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
    return (tag.get("content") or "").strip() if tag else ""


def _extract_json_ld(soup):
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
            if isinstance(data, dict) and data.get("@type") in (
                "Organization", "Corporation", "LocalBusiness"
            ):
                return data
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and "Organization" in str(item.get("@type", "")):
                        return item
        except Exception:
            continue
    return {}


# ---------------------------------------------------------------------------
# Hiring / jobs scraper — hits /company/<slug>/jobs/
# ---------------------------------------------------------------------------
def _scrape_jobs(slug: str) -> dict:
    """
    Fetch open job listings from the public LinkedIn jobs page for a company.

    Returns a dict:
      {
        "is_hiring":    bool,
        "total_jobs":   int or None,   # number shown in page title / heading
        "jobs":         [              # up to 15 listings
          {
            "title":     str,
            "location":  str,
            "type":      str,   # Full-time / Part-time / Contract etc.
            "posted":    str,   # "2 days ago", "1 week ago" etc.
            "url":       str,
          }, ...
        ],
        "hiring_note":  str,   # e.g. "Actively hiring" or "No open roles found"
      }
    """
    jobs_url = f"https://www.linkedin.com/company/{slug}/jobs/"
    print(f"[jobs] Fetching: {jobs_url}")

    try:
        time.sleep(RATE_LIMIT_SLEEP)
        resp = _SESSION.get(jobs_url, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            print(f"[jobs] HTTP {resp.status_code}")
            return _empty_hiring()

        soup = BeautifulSoup(resp.text, "lxml")
        text = soup.get_text(separator="\n")

        # ── Total job count ───────────────────────────────────────────
        total_jobs = None
        # LinkedIn often renders: "123 jobs at CompanyName" or "See all 45 jobs"
        m = re.search(r'(\d[\d,]*)\s*(?:open\s+)?jobs?', text, re.IGNORECASE)
        if m:
            raw_num = m.group(1).replace(",", "")
            try:
                total_jobs = int(raw_num)
            except ValueError:
                pass

        # ── Individual job cards ──────────────────────────────────────
        jobs = []

        # LinkedIn public job cards: <li class="...job-result-card...">
        # or <div class="base-card"> / <div class="job-search-card">
        card_selectors = [
            "li.job-search-card",
            "li.jobs-search__result-item",
            "div.base-card",
            "div.job-search-card",
            "li[class*='job']",
        ]

        cards = []
        for sel in card_selectors:
            cards = soup.select(sel)
            if cards:
                break

        for card in cards[:15]:
            # Title
            title = ""
            for title_sel in (
                "h3.base-search-card__title",
                "h3.job-search-card__title",
                "h3[class*='title']",
                "a[class*='title']",
                "h3", "h4",
            ):
                el = card.select_one(title_sel)
                if el:
                    title = el.get_text(strip=True)
                    break

            # Location
            location = ""
            for loc_sel in (
                "span.job-search-card__location",
                "span[class*='location']",
                "div[class*='location']",
            ):
                el = card.select_one(loc_sel)
                if el:
                    location = el.get_text(strip=True)
                    break

            # Job type (Full-time etc.)
            job_type = ""
            for type_sel in (
                "span[class*='employment-type']",
                "span[class*='job-type']",
                "li[class*='job-criteria']",
            ):
                el = card.select_one(type_sel)
                if el:
                    job_type = el.get_text(strip=True)
                    break
            # Also try regex on card text
            if not job_type:
                card_text = card.get_text(" ")
                m_type = re.search(
                    r'\b(Full[\-\s]?time|Part[\-\s]?time|Contract|Internship|Temporary|'
                    r'Freelance|Remote|Hybrid|On[\-\s]?site)\b',
                    card_text, re.IGNORECASE
                )
                if m_type:
                    job_type = m_type.group(1).strip()

            # Posted date
            posted = ""
            time_el = card.find("time")
            if time_el:
                posted = (time_el.get("datetime") or time_el.get_text(strip=True) or "").strip()
            if not posted:
                for posted_sel in (
                    "span[class*='date']",
                    "time[class*='date']",
                    "div[class*='listdate']",
                ):
                    el = card.select_one(posted_sel)
                    if el:
                        posted = el.get_text(strip=True)
                        break

            # Job URL
            job_url = ""
            a_tag = card.find("a", href=True)
            if a_tag:
                href = a_tag["href"]
                if "linkedin.com" in href:
                    job_url = href.split("?")[0]   # strip tracking params
                elif href.startswith("/"):
                    job_url = "https://www.linkedin.com" + href.split("?")[0]

            if title:  # only add if we at least have a title
                jobs.append({
                    "title":    title,
                    "location": location,
                    "type":     job_type,
                    "posted":   posted,
                    "url":      job_url,
                })

        # ── Fallback: parse plain text if no structured cards found ──
        if not jobs:
            # Try JSON-LD — some pages embed job postings
            for script in soup.find_all("script", type="application/ld+json"):
                try:
                    data = json.loads(script.string or "")
                    items = data if isinstance(data, list) else [data]
                    for item in items:
                        if item.get("@type") == "JobPosting":
                            jobs.append({
                                "title":    item.get("title", ""),
                                "location": (item.get("jobLocation") or {})
                                             .get("address", {})
                                             .get("addressLocality", ""),
                                "type":     item.get("employmentType", ""),
                                "posted":   item.get("datePosted", ""),
                                "url":      item.get("url", ""),
                            })
                except Exception:
                    continue

        is_hiring    = bool(jobs) or (total_jobs is not None and total_jobs > 0)
        hiring_note  = (
            f"Actively hiring — {total_jobs} open role{'s' if total_jobs != 1 else ''} found"
            if total_jobs and total_jobs > 0
            else ("Actively hiring — open roles found" if jobs
                  else "No open roles found on LinkedIn currently")
        )

        return {
            "is_hiring":   is_hiring,
            "total_jobs":  total_jobs,
            "jobs":        jobs,
            "hiring_note": hiring_note,
            "jobs_url":    jobs_url,
        }

    except Exception as e:
        print(f"[jobs] Error: {e}")
        return _empty_hiring()


def _empty_hiring() -> dict:
    return {
        "is_hiring":   False,
        "total_jobs":  None,
        "jobs":        [],
        "hiring_note": "Could not fetch hiring data.",
        "jobs_url":    "",
    }


# ---------------------------------------------------------------------------
# People / employees page  —  /company/<slug>/people/
# ---------------------------------------------------------------------------
def _scrape_people(slug: str) -> dict:
    """
    Scrapes linkedin.com/company/<slug>/people/
    Returns top skills, top universities, top companies (alumni from/to),
    and employee function breakdown.
    """
    url = f"https://www.linkedin.com/company/{slug}/people/"
    print(f"[people] Fetching: {url}")
    empty = {"top_skills": [], "top_universities": [], "top_companies": [],
             "functions": [], "people_url": url}
    try:
        time.sleep(RATE_LIMIT_SLEEP)
        resp = _SESSION.get(url, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            print(f"[people] HTTP {resp.status_code}")
            return empty

        soup = BeautifulSoup(resp.text, "lxml")
        text = soup.get_text(separator="\n")

        # ── Top skills ────────────────────────────────────────────────
        top_skills = []
        for heading in soup.find_all(
            lambda t: t.name in ("h2","h3","h4","h5","strong","b")
            and "skill" in t.get_text(strip=True).lower()
        ):
            parent = heading.find_parent(["section","div","ul","ol"]) or heading.parent
            if parent:
                for el in parent.find_all(["li","span","a","p"])[:15]:
                    s = el.get_text(strip=True)
                    if 2 < len(s) < 50 and s not in top_skills:
                        top_skills.append(s)
            if top_skills: break

        if not top_skills:
            m = re.search(
                r'(?:top skills?|skills? at|employee skills?)\s*[:\-]?\s*([^\n]{5,300})',
                text, re.IGNORECASE
            )
            if m:
                top_skills = [s.strip() for s in re.split(r'[,·•|]', m.group(1))
                              if 2 < len(s.strip()) < 50][:8]

        # ── Top universities ──────────────────────────────────────────
        top_universities = []
        for heading in soup.find_all(
            lambda t: t.name in ("h2","h3","h4","h5","strong","b")
            and any(k in t.get_text(strip=True).lower()
                    for k in ("universit", "college", "school", "education", "studied"))
        ):
            parent = heading.find_parent(["section","div","ul","ol"]) or heading.parent
            if parent:
                for el in parent.find_all(["li","span","a","p"])[:10]:
                    s = el.get_text(strip=True)
                    if 3 < len(s) < 80 and s not in top_universities:
                        top_universities.append(s)
            if top_universities: break

        if not top_universities:
            m = re.search(
                r'(?:top schools?|universities|colleges?|alumni from)\s*[:\-]?\s*([^\n]{5,300})',
                text, re.IGNORECASE
            )
            if m:
                top_universities = [s.strip() for s in re.split(r'[,·•|\n]', m.group(1))
                                    if 3 < len(s.strip()) < 80][:6]

        # ── Top companies (where employees came from / went to) ───────
        top_companies = []
        for heading in soup.find_all(
            lambda t: t.name in ("h2","h3","h4","h5","strong","b")
            and any(k in t.get_text(strip=True).lower()
                    for k in ("where they work", "came from", "went to",
                              "also work", "top companies", "previous company"))
        ):
            parent = heading.find_parent(["section","div","ul","ol"]) or heading.parent
            if parent:
                for el in parent.find_all(["li","span","a","p"])[:10]:
                    s = el.get_text(strip=True)
                    if 2 < len(s) < 60 and s not in top_companies:
                        top_companies.append(s)
            if top_companies: break

        # ── Function/department breakdown ─────────────────────────────
        # LinkedIn shows "Engineering (32%), Sales (18%)..." on people page
        functions = []
        func_pattern = re.compile(
            r'(Engineering|Sales|Marketing|Operations|Finance|HR|'
            r'Human Resources|Product|Design|Research|Legal|IT|'
            r'Customer Success|Business Development|Support|'
            r'Data|Analytics|Consulting)\s*[\(\:]?\s*(\d+\s*%)?',
            re.IGNORECASE
        )
        for m in func_pattern.finditer(text):
            func_name = m.group(1).strip().title()
            pct       = m.group(2).strip() if m.group(2) else ""
            entry = {"function": func_name, "pct": pct}
            if not any(f["function"] == func_name for f in functions):
                functions.append(entry)
        functions = functions[:8]

        print(f"[people] skills={len(top_skills)}, unis={len(top_universities)}, "
              f"companies={len(top_companies)}, functions={len(functions)}")

        return {
            "top_skills":       top_skills[:8],
            "top_universities": top_universities[:6],
            "top_companies":    top_companies[:6],
            "functions":        functions,
            "people_url":       url,
        }

    except Exception as e:
        print(f"[people] Error: {e}")
        return empty


# ---------------------------------------------------------------------------
# Similar companies + affiliated  —  parsed from main company page sidebar
# ---------------------------------------------------------------------------
def _scrape_extra_company_data(soup, slug: str) -> dict:
    """
    Extracts from the already-fetched company page:
    - stock ticker / exchange
    - similar companies (People also viewed)
    - affiliated companies (subsidiaries / parent)
    """
    text = soup.get_text(separator="\n")

    # ── Stock ticker ──────────────────────────────────────────────────
    ticker = ""
    m = re.search(
        r'\b(NYSE|NASDAQ|NSE|BSE|LSE|TSX)\s*[:\-]?\s*([A-Z]{1,6})\b',
        text, re.IGNORECASE
    )
    if m:
        ticker = f"{m.group(1).upper()}: {m.group(2).upper()}"
    if not ticker:
        m = re.search(
            r'(?:stock|ticker|listed as|trading as|traded as)\s*[:\-]?\s*'
            r'([A-Z]{1,6})\s*(?:on\s*(NYSE|NASDAQ|NSE|BSE))?',
            text, re.IGNORECASE
        )
        if m:
            exchange = m.group(2).upper() if m.group(2) else ""
            ticker   = f"{exchange + ': ' if exchange else ''}{m.group(1).upper()}"

    # ── Similar / also-viewed companies ──────────────────────────────
    similar_companies = []
    for heading in soup.find_all(
        lambda t: t.name in ("h2","h3","h4","h5","strong","section")
        and any(k in t.get_text(strip=True).lower()
                for k in ("similar", "also viewed", "people also", "related"))
    ):
        parent = heading.find_parent(["section","div","ul","ol"]) or heading.parent
        if parent:
            for a in parent.find_all("a", href=re.compile(r'/company/'))[:8]:
                name = a.get_text(strip=True)
                href = a.get("href","")
                mm   = re.search(r'/company/([\w\-]+)', href)
                co_slug = mm.group(1) if mm else ""
                if name and 2 < len(name) < 80 and co_slug:
                    entry = {
                        "name": name,
                        "url":  f"https://www.linkedin.com/company/{co_slug}/",
                    }
                    if not any(s["name"] == name for s in similar_companies):
                        similar_companies.append(entry)
        if similar_companies: break

    if not similar_companies:
        m = re.search(
            r'(?:similar companies|people also viewed|also viewed)\s*[:\-]?\s*([^\n]{5,300})',
            text, re.IGNORECASE
        )
        if m:
            for name in re.split(r'[,·•|\n]', m.group(1)):
                name = name.strip()
                if 2 < len(name) < 80:
                    similar_companies.append({"name": name, "url": ""})
        similar_companies = similar_companies[:6]

    # ── Affiliated companies ──────────────────────────────────────────
    affiliated_companies = []
    for heading in soup.find_all(
        lambda t: t.name in ("h2","h3","h4","h5","strong","section")
        and any(k in t.get_text(strip=True).lower()
                for k in ("affiliated", "subsidiary", "subsidiaries",
                          "affiliated companies", "group companies"))
    ):
        parent = heading.find_parent(["section","div","ul","ol"]) or heading.parent
        if parent:
            for a in parent.find_all("a", href=re.compile(r'/company/'))[:6]:
                name = a.get_text(strip=True)
                href = a.get("href","")
                if name and 2 < len(name) < 80:
                    if not any(s["name"] == name for s in affiliated_companies):
                        affiliated_companies.append({"name": name, "url": href})
        if affiliated_companies: break

    return {
        "ticker":              ticker,
        "similar_companies":   similar_companies[:6],
        "affiliated_companies": affiliated_companies[:6],
    }


# ---------------------------------------------------------------------------
# Enrich jobs data  —  aggregate dept breakdown from job titles
# ---------------------------------------------------------------------------
def _enrich_jobs(jobs: list) -> dict:
    """
    From a list of job dicts, infer:
    - dept_breakdown: top departments being hired for
    - work_modes: Remote / Hybrid / On-site split
    - seniority_mix: Entry / Mid / Senior / Lead / Director split
    """
    _DEPT_MAP = {
        "Engineering":        ["engineer","developer","swe","sde","devops","backend","frontend",
                               "fullstack","architect","data engineer","ml","machine learning",
                               "cloud","infrastructure","qa","test","security","ios","android"],
        "Product":            ["product manager","pm","product owner","program manager"],
        "Design":             ["designer","ux","ui","creative","brand","visual"],
        "Data & Analytics":   ["data analyst","data scientist","analyst","analytics","bi ",
                               "business intelligence","insight"],
        "Sales":              ["sales","account executive","ae ","business development",
                               "sdr","bdr","revenue","partnerships"],
        "Marketing":          ["marketing","growth","seo","content","brand","social media",
                               "demand gen","communications","pr ","public relations"],
        "Operations":         ["operations","ops","supply chain","logistics","procurement",
                               "finance","accounting","legal","compliance","hr","people"],
        "Customer Success":   ["customer success","csm","support","account manager",
                               "implementation","solutions engineer"],
        "Research":           ["research","scientist","researcher","r&d"],
        "Leadership":         ["vp ","vice president","director","head of","chief","cto",
                               "ceo","cmo","coo","ciso"],
    }
    _SENIORITY = {
        "Entry":    ["intern","junior","jr.","associate","entry","graduate","trainee","fresher"],
        "Mid":      ["engineer","analyst","specialist","manager","lead" ],
        "Senior":   ["senior","sr.","staff","principal","expert"],
        "Lead/Staff":["lead","staff","principal"],
        "Director": ["director","head of","vp ","vice president"],
        "Executive":["chief","cto","ceo","cmo","coo","c-suite"],
    }
    _MODES = {
        "Remote":   ["remote","work from home","wfh","fully remote"],
        "Hybrid":   ["hybrid"],
        "On-site":  ["on-site","onsite","in-office","in office","office"],
    }

    dept_count  = {}
    mode_count  = {}
    sen_count   = {}

    for job in jobs:
        title_low    = (job.get("title")    or "").lower()
        location_low = (job.get("location") or "").lower()
        type_low     = (job.get("type")     or "").lower()
        combined     = f"{title_low} {location_low} {type_low}"

        # Dept
        matched_dept = None
        for dept, keywords in _DEPT_MAP.items():
            if any(kw in title_low for kw in keywords):
                matched_dept = dept
                break
        if not matched_dept:
            matched_dept = "Other"
        dept_count[matched_dept] = dept_count.get(matched_dept, 0) + 1

        # Work mode
        for mode, keywords in _MODES.items():
            if any(kw in combined for kw in keywords):
                mode_count[mode] = mode_count.get(mode, 0) + 1
                break

        # Seniority
        for level, keywords in _SENIORITY.items():
            if any(kw in title_low for kw in keywords):
                sen_count[level] = sen_count.get(level, 0) + 1
                break

    total = len(jobs) or 1

    dept_breakdown = sorted(
        [{"dept": k, "count": v, "pct": round(v/total*100)}
         for k,v in dept_count.items() if k != "Other"],
        key=lambda x: -x["count"]
    )[:6]

    work_modes = [
        {"mode": k, "count": v, "pct": round(v/total*100)}
        for k,v in sorted(mode_count.items(), key=lambda x: -x[1])
    ]

    seniority_mix = [
        {"level": k, "count": v, "pct": round(v/total*100)}
        for k,v in sorted(sen_count.items(), key=lambda x: -x[1])
    ]

    return {
        "dept_breakdown": dept_breakdown,
        "work_modes":     work_modes,
        "seniority_mix":  seniority_mix,
    }


def _parse_full_page(soup, input_name, url):
    jld  = _extract_json_ld(soup)
    text = soup.get_text(separator="\n")

    # Name
    name = (jld.get("name") or _meta(soup, "og:title")
            or (soup.find("h1") or object()).get_text(strip=True) or input_name)
    name = re.sub(r'\s*\|\s*LinkedIn\s*$', '', name, flags=re.IGNORECASE).strip()

    # Logo — og:image is the most reliable source
    logo = _meta(soup, "og:image") or _meta(soup, "twitter:image") or ""
    if logo and any(x in logo for x in ("default", "placeholder", "ghostImage")):
        logo = ""
    if not logo:
        h1 = soup.find("h1")
        if h1:
            img = h1.find_previous("img") or h1.find_next("img")
            if img and str(img.get("src", "")).startswith("http"):
                logo = img["src"]

    # Tagline & about
    og_desc = _meta(soup, "og:description") or _meta(soup, "description") or ""
    tagline  = og_desc.split(".")[0].strip()
    about    = ""
    for kw in ("About us", "Overview", "About"):
        h = soup.find(lambda t: t.name in ("h2","h3","h4") and kw.lower() in t.get_text(strip=True).lower())
        if h:
            p = h.find_next("p")
            if p:
                about = p.get_text(" ", strip=True)
                break
    if not about:
        about = jld.get("description", "") or og_desc

    # Website
    website = ""
    jld_url = jld.get("url", "")
    if jld_url and "linkedin.com" not in jld_url:
        website = jld_url
    if not website:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if (href.startswith("http") and "linkedin.com" not in href
                    and "google" not in href):
                txt = a.get_text(strip=True).lower()
                if any(k in txt for k in ("website","visit","www.",".com",".in",".io",".ai")):
                    website = href
                    break

    # Location
    location = ""
    addr = jld.get("address") or {}
    if isinstance(addr, dict):
        parts = [addr.get(k,"") for k in ("streetAddress","addressLocality","addressRegion","addressCountry")]
        location = ", ".join(p for p in parts if p)
    if not location:
        m = re.search(r'(?:headquarters?|hq|location|based in)\s*[:\-]?\s*([A-Za-z ,\.\-]{4,80})',
                      text, re.IGNORECASE)
        if m:
            location = m.group(1).strip().split("\n")[0]

    # Industry
    industry = jld.get("industry", "") or ""
    if not industry:
        m = re.search(r'(?:industry)\s*[:\-]?\s*([A-Za-z &\/,\-]{3,60})', text, re.IGNORECASE)
        if m:
            industry = m.group(1).strip().split("\n")[0]

    # Employees
    employee_count = ""
    emp = jld.get("numberOfEmployees") or {}
    if isinstance(emp, dict):
        employee_count = str(emp.get("value", ""))
    elif emp:
        employee_count = str(emp)
    if not employee_count:
        m = re.search(r'([\d,\.\+]+\s*(?:K|M)?)[^\n]*(?:employees?|people|members?)',
                      text, re.IGNORECASE)
        if m:
            employee_count = m.group(0).strip()[:60]

    employee_range = ""
    m = re.search(r'(\d[\d,]*\s*[-–]\s*\d[\d,]*\s*(?:employees?|people))', text, re.IGNORECASE)
    if m:
        employee_range = m.group(1).strip()

    # Founded
    founded = str(jld.get("foundingDate", "") or "")
    if not founded:
        m = re.search(r'(?:founded|established|since)\s*[:\-]?\s*(\d{4})', text, re.IGNORECASE)
        if m:
            founded = m.group(1)

    # Company type
    company_type = ""
    m = re.search(
        r'(?:company type|type|organisation type)\s*[:\-]?\s*'
        r'(Public(?:ly)?(?:\s+\w+)?|Private|Nonprofit|Non-?profit|Government|'
        r'Educational|Partnership|Self[- ]?employed)',
        text, re.IGNORECASE
    )
    if m:
        company_type = m.group(1).strip()

    # Specialties
    specialties = []
    spec_raw = jld.get("knowsAbout") or []
    if isinstance(spec_raw, list):
        specialties = [s for s in spec_raw if isinstance(s, str)]
    if not specialties:
        m = re.search(
            r'(?:specialties?|specializ[ae]s? in|expertise)\s*[:\-]?\s*([^\n]{5,300})',
            text, re.IGNORECASE
        )
        if m:
            specialties = [s.strip() for s in re.split(r'[,·•|;]', m.group(1))
                           if 2 < len(s.strip()) < 60][:12]

    # Followers
    followers = ""
    m = re.search(r'([\d,\.]+\s*(?:K|M)?)\s*(?:followers?)', text, re.IGNORECASE)
    if m:
        followers = m.group(0).strip()[:50]

    # Funding
    funding = ""
    m = re.search(
        r'(?:funding|raised|series [A-Z]|seed|total funding)\s*[:\-]?\s*'
        r'(\$[\d,\.]+\s*(?:M|B|K|million|billion)?)',
        text, re.IGNORECASE
    )
    if m:
        funding = m.group(0).strip()[:80]

    # LinkedIn URL
    canonical_tag = soup.find("link", rel="canonical")
    linkedin_url  = (canonical_tag.get("href") if canonical_tag else None) or url

    # ── Derive slug ───────────────────────────────────────────────────
    slug_m = re.search(r'linkedin\.com/company/([\w\-]+)', linkedin_url or url)
    slug   = slug_m.group(1) if slug_m else ""

    # ── Hiring / jobs ─────────────────────────────────────────────────
    hiring     = _scrape_jobs(slug) if slug else _empty_hiring()
    jobs_extra = _enrich_jobs(hiring.get("jobs", []))
    hiring["dept_breakdown"] = jobs_extra["dept_breakdown"]
    hiring["work_modes"]     = jobs_extra["work_modes"]
    hiring["seniority_mix"]  = jobs_extra["seniority_mix"]

    # ── People page ───────────────────────────────────────────────────
    people = _scrape_people(slug) if slug else {
        "top_skills": [], "top_universities": [], "top_companies": [],
        "functions": [], "people_url": "",
    }

    # ── Extra company-page data ───────────────────────────────────────
    extra = _scrape_extra_company_data(soup, slug)

    # Social links
    social_links = {}
    for platform, pat in {
        "twitter":   r'twitter\.com/[\w]+',
        "instagram": r'instagram\.com/[\w\.]+',
        "facebook":  r'facebook\.com/[\w\.]+',
        "youtube":   r'youtube\.com/(?:c/|channel/|user/)?[\w\-]+',
        "github":    r'github\.com/[\w\-]+',
    }.items():
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            social_links[platform] = "https://" + m.group(0)

    # Affiliated (simple string fallback)
    affiliated = ""
    m = re.search(r'(?:parent company|subsidiary of|part of)\s*[:\-]?\s*([A-Za-z0-9 ,\.]+)',
                  text, re.IGNORECASE)
    if m:
        affiliated = m.group(1).strip()[:80]

    error = None
    page_lower = text.lower()
    if any(p in page_lower for p in ("sign in","join now")) and not about and not location:
        error = "LinkedIn returned limited data (partial login wall). Fields extracted where possible."

    return {
        "name":                name,
        "logo":                logo,
        "tagline":             tagline,
        "about":               about,
        "website":             website,
        "location":            location,
        "industry":            industry,
        "employee_count":      employee_count or employee_range,
        "employee_range":      employee_range,
        "founded":             founded,
        "company_type":        company_type,
        "specialties":         specialties,
        "followers":           followers,
        "funding":             funding,
        "affiliated":          affiliated,
        "social_links":        social_links,
        "hiring":              hiring,
        "people":              people,
        "ticker":              extra["ticker"],
        "similar_companies":   extra["similar_companies"],
        "affiliated_companies": extra["affiliated_companies"],
        "linkedin_url":        linkedin_url,
        "error":               error,
    }


def _error_result(msg, name):
    empty_people = {"top_skills": [], "top_universities": [], "top_companies": [],
                    "functions": [], "people_url": ""}
    return {
        "name": name, "logo": "", "tagline": "", "about": "",
        "website": "", "location": "", "industry": "",
        "employee_count": "", "employee_range": "", "founded": "",
        "company_type": "", "specialties": [], "followers": "",
        "funding": "", "affiliated": "", "social_links": {},
        "hiring": _empty_hiring(),
        "people": empty_people,
        "ticker": "",
        "similar_companies": [],
        "affiliated_companies": [],
        "linkedin_url": f"https://www.linkedin.com/company/{_name_to_slug(name) if name else 'unknown'}/",
        "error": msg,
    }


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else "Google"
    print(f"\nSuggestions for: {q}")
    for s in suggest_companies(q, 5):
        print(f"  {s['name']:<35}  slug={s['slug']}")
    print(f"\nFull scrape: {q}")
    r = scrape_company(q)
    for k, v in r.items():
        if k != "about":
            print(f"  {k:<18}: {v}")
    print(f"  about: {(r.get('about') or '')[:120]}...")