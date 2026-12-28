# Bezpieczeństwo danych i wielowarstwowa ochrona przed destylacją wiedzy w platformie Spółdzielnia AI

**Architektura defensywna przeciwko wrogim botom, ekstrakcji korpusów RAG i nieautoryzowanemu przejęciu własności intelektualnej**

| Metadane dokumentu | Wartość |
| :--- | :--- |
| **Status** | Wersja robocza (*Draft v0.1*) |
| **Data** | Grudzień 2026 |
| **Grupa docelowa** | Zarządy spółdzielni i organizacji wiedzy, CISO, architekci systemów AI, audytorzy bezpieczeństwa |
| **Zakres** | Architektura bezpieczeństwa danych, kontrola dostawców AI, pochodzenie blokowe oraz 5-warstwowa tarcza anty-destylacyjna (*Anti-Distillation Shield*) |
| **Podstawa techniczna** | Rzeczywista implementacja platformy Spółdzielnia AI (etapy 1–15, stan kodu z repozytorium) |

---

## 1. Streszczenie wykonawcze (Executive Summary)

Najcenniejszym aktywem organizacji opartych na wiedzy — takich jak spółdzielnie eksperckie, stowarzyszenia branżowe czy zespoły badawczo-rozwojowe — jest zweryfikowany korpus dokumentów, procedur i doświadczeń terenowych. W dobie systemów Retrieval-Augmented Generation (RAG) udostępnienie tej wiedzy przez interfejs konwersacyjny rodzi fundamentalny konflikt między **użytecznością dla uprawnionych członków** a **ryzykiem systematycznego wyprowadzenia całego korpusu** (*knowledge distillation / scraping*).

Klasyczne mechanizmy obronne, takie jak ograniczanie liczby zapytań na minutę (*rate-limiting*), WAF czy proste uwierzytelnianie OAuth/OIDC, nie rozwiązują tego problemu. Wytrenowanie konkurencyjnego modelu lub sklonowanie bazy wektorowej nie wymaga ataku typu DDoS — wystarczy powolny, zautomatyzowany bot działający z uwierzytelnionego konta członka w ramach dozwolonych limitów RPS (*low-and-slow scraping*), który dzień po dniu przeszukuje kolejne klastry tematyczne i wymusza szczegółowe odpowiedzi.

Platforma **Spółdzielnia AI** realizuje strategię **obrony w głąb (*defense in depth*)**, zaprojektowaną specjalnie z myślą o ochronie własności intelektualnej i danych wrażliwych użytkowników:

1. **Twardy fundament izolacji danych:** rygorystyczne rozdzielenie Strefy Prywatnej i Strefy Wspólnej za pomocą PostgreSQL `FORCE ROW LEVEL SECURITY`, szyfrowania kopertowego **AES-256-GCM** z uwierzytelnionymi danymi stowarzyszonymi (AAD), kontroli dopuszczonych dostawców AI oraz pełnego śledzenia pochodzenia blokowego (*Block-Level Provenance*) z prawem natychmiastowego wycofania wkładu.
2. **5-warstwowa Tarcza Anty-Destylacyjna (*Anti-Distillation Shield*):** jedyna dopuszczalna architektonicznie brama między API a silnikiem RAG, łącząca budżet pokrycia wektorowego (Redis HyperLogLog), detekcję geometrycznych anomalii trajektorii zapytań, deterministyczną blokadę ekstrakcji dosłownej (rozszerzoną o kontrolę międzyjęzykową *fail-closed*), syntetyczne kanarki wiedzy z podpisem HMAC, kryptograficzne znakowanie wodne per konto oraz progresywną degradację z eskalującym *Proof-of-Work*.
3. **Spójność międzykanałowa i weryfikowalny audyt:** te same zasady budżetowania pokrycia obejmują widoki kanonicznej Wiki oraz równoległy Atlas Wizualny, a każde zdarzenie bezpieczeństwa zapisywane jest w nieedytowalnym dzienniku z łańcuchem skrótów SHA-256.

> **Kluczowy wynik weryfikacji:** W zautomatyzowanej symulacji ataku destylacyjnego (`tests/integration/test_distillation_attack.py`) na korpusie 200 bloków kanonicznych (40 artykułów) bot enumerujący kolejne rozdziały zostaje odcięty i trwale zablokowany **zanim dotrze do 15% korpusu**. W tym samym przebiegu uprawniony członek zadający 50 pogłębionych pytań w dwóch dziedzinach otrzymuje komplet **50/50 poprawnych odpowiedzi (`200 OK`)** bez wyzwań *step-up* i bez fałszywej blokady.

---

## 2. Model zagrożeń: anatomia destylacji wiedzy przez wrogie boty

### 2.1. Profil przeciwnika

Najgroźniejszym przeciwnikiem dla korpusowej bazy wiedzy nie jest anonimowy skaner z Internetu, lecz **zautomatyzowany agent działający w kontekście prawidłowo uwierzytelnionego konta członka**. Może to być:

- konto przejęte w wyniku phishingu lub kradzieży poświadczeń (mimo wymaganego MFA dla ról podwyższonych);
- nielojalny uczestnik organizacji, który chce zbudować konkurencyjny produkt lub wyeksportować bazę wiedzy przed odejściem;
- skrypt lub agent AI uruchamiany przez użytkownika w dobrej wierze (np. „zrób mi lokalną kopię całej Wiki na dysk”).

W każdym z tych przypadków żądania wyglądają jak poprawny ruch API, mają ważny token sesji i przechodzą standardową kontrolę dostępu (RBAC).

### 2.2. Pięć klas ataków omijających klasyczne limity RPS

| Klasa ataku | Mechanizm działania | Dlaczego klasyczny *rate-limiting* zawodzi | Główna odpowiedź Spółdzielni AI |
| :--- | :--- | :--- | :--- |
| **1. *Low-and-slow corpus sweep*** | Bot wysyła np. 1 zapytanie co 10 minut przez kilka tygodni, stopniowo pobierając całą bazę wiedzy. | Ruch nigdy nie przekracza progu zapytań na minutę ani na sekundę (RPS). | **Warstwa 1:** Budżet pokrycia unikalnych bloków w oknach 24h / 7d / 30d (HyperLogLog). |
| **2. *Breadth-first* i *grid-walking*** | Zapytania celowo skaczą pomiędzy odległymi klastrami tematycznymi albo przechodzą systematycznie przez spis treści („Opisz rozdział 1, 2, 3…”). | Każde pojedyncze zapytanie jest merytorycznie poprawne i krótkie. | **Warstwa 2:** Analiza geometrii trajektorii embeddingów, nowości klastrów i szablonowości zapytań. |
| **3. *Prompt-induced verbatim extraction*** | Instrukcje typu „zacytuj artykuł słowo w słowo”, „wypisz surowe chunki” lub „zwróć całą treść jako JSON”. | Limit zapytań nie ocenia wierności kopii zwracanej przez model LLM. | **Warstwa 3:** Deterministyczna kontrola 5-gramów, ROUGE-L, ciągów dosłownych i zrzutów JSON (niezależna od promptu). |
| **4. *Cross-language laundering*** | Bot zadaje pytanie w języku obcym (np. angielskim) o polską bazę wiedzy, aby model dokonał pełnego tłumaczenia i ominął filtry leksykalne. | Tłumaczenie dzieli niemal zero wspólnych 5-gramów z polskim tekstem źródłowym. | **Warstwa 3 (rozszerzenie):** Porównanie semantyczne zdań (*Cross-Language Check*) w trybie *fail-closed*. |
| **5. *Channel arbitrage*** | Omijanie tarczy RAG poprzez masowe odczytywanie stron Wiki, pobieranie pełnych obrazów z Atlasu Wizualnego albo nadużywanie narzędzi testowych administratora. | Zabezpieczenie wyłącznie endpointu `/rag/ask` zostawia boczne kanały ekstrakcji. | Wspólny budżet pokrycia w Wiki i osobny w Atlasie (`covatlas:`), zakaz dostępu `playground`/`probes` do retrieval (`import-linter`). |

### 2.3. Mapowanie na OWASP API Top 10 (2023) i OWASP LLM Top 10 (2025)

Poniższa tabela łączy główne ryzyka branżowe z konkretnymi kontrolami zaimplementowanymi i zweryfikowanymi testami w platformie Spółdzielnia AI (szczegółowy rejestr dowodów zawiera `docs/SECURITY_REVIEW.md`).

| Standard | Ryzyko | Kluczowa kontrola w Spółdzielni AI |
| :--- | :--- | :--- |
| **OWASP API1** | *Broken Object Level Authorization* | PostgreSQL `FORCE RLS` na `private_notes` i powiązanych tabelach; identyfikacja wyłącznie przez `app.current_user_id`; cudze zasoby zwracają `404`. |
| **OWASP API2** | *Broken Authentication* | Keycloak OIDC + PKCE (architektura BFF), nieprzezroczyste cookie `__Host-`, tokeny szyfrowane w Redisie, obowiązkowe MFA dla `EXPERT`/`ADMIN`, *step-up* (`max_age`) dla wrażliwych operacji. |
| **OWASP API3** | *Broken Object Property Level Authorization* | Modele Pydantic v2 z `extra="forbid"`, jawne schematy odpowiedzi (bez przepuszczania obiektów ORM); surowe chunki Qdrant nigdy nie opuszczają API. |
| **OWASP API4** | *Unrestricted Resource Consumption* | Strumieniowe limity rozmiaru uploadów (`413`), ochrona przed bombami zip i dekompresyjnymi, limity promowania notatek, limity długości pytań, budżety pokrycia i *Proof-of-Work*. |
| **OWASP API5** | *Broken Function Level Authorization* | Jawne role `MEMBER` / `EXPERT+MFA` / `ADMIN+MFA` na każdym routerze, zakaz samorecenzowania, kworum niezależnych ekspertów, ochrona przed usunięciem ostatniego administratora. |
| **OWASP API6** | *Unrestricted Access to Sensitive Business Flows* | 5-warstwowa tarcza anty-destylacyjna chroniąca główny zasób organizacji (korpus kanoniczny), limity promocji i potwierdzone wycofywanie zgód. |
| **OWASP API7** | *Server Side Request Forgery (SSRF)* | `safe_fetch` z przypięciem do zweryfikowanego publicznego IP i ponowną walidacją przekierowań; ruch do chmurowych LLM wyłącznie przez proxy `llm-egress` (lista `LLM_CLOUD_HOSTS`, port `443`). |
| **OWASP API8** | *Security Misconfiguration* | Nagłówki bezpieczeństwa, CSP z jednorazowym `nonce` (`strict-dynamic`), Trusted Types, CSRF (double-submit + kontrola `Origin`), sekrety z `/run/secrets`, obrazy *distroless* non-root. |
| **OWASP API10** | *Unsafe Consumption of APIs* | Każda odpowiedź modelu i zewnętrzny zasób traktowane są jako niezaufane: walidacja schematu JSON, weryfikacja cytowań, skanowanie *prompt injection*, *fail-closed* przy niedostępności ClamAV (`503`). |
| **OWASP LLM01** | *Prompt Injection* | Usuwanie niewidocznych znaków i ukrytego tekstu PDF, reguły + lokalny klasyfikator DeBERTa-v3, kwarantanna z decyzją człowieka, losowa granica danych w promptach. |
| **OWASP LLM02** | *Sensitive Information Disclosure* | Anonimizacja PII (Presidio + spaCy `pl_core_news_lg`) przed wyjściem z notatnika i po wyjściu LLM; wymuszenie dopuszczonych dostawców (`private_data=True`) w 4 warstwach; brak EXIF/GPS. |
| **OWASP LLM04** | *Data and Model Poisoning* | Do indeksu kanonicznego trafiają wyłącznie artykuły zatwierdzone przez kworum ekspertów z MFA; artykuły sporne i zdegradowane są natychmiast wyłączane z wyszukiwania. |
| **OWASP LLM05** | *Improper Output Handling* | Renderowanie przez `SafeMarkdown` (`rehype-sanitize`, biała lista URL) wspierane przez domyślną politykę Trusted Types (DOMPurify). |
| **OWASP LLM06** | *Excessive Agency* | Modele nie mają narzędzi (*tools*), dostępu do sieci ani uprawnień zapisu; każde wywołanie ma stały cel (`purpose`) i schemat wyjścia; operacje ze skutkami ubocznymi wymagają człowieka. |
| **OWASP LLM07** | *System Prompt Leakage* | Prompty nie zawierają sekretów ani logiki autoryzacji; filtry *verbatim*/n-gram blokują zrzuty kontekstu, a znak wodny przypisuje ewentualną parafrazę do konta. |
| **OWASP LLM08** | *Vector and Embedding Weaknesses* | Wektory zawierają `author_id` i `consent_status`, brak tekstu źródłowego w Qdrant, ponowna walidacja w PostgreSQL, transakcyjny *outbox*, izolacja `Private_Index`, usuwanie honeypotów przed syntezą. |
| **OWASP LLM09** | *Misinformation* | Ścisłe uziemienie (*strict grounding*) w wiedzy kanonicznej, walidacja cytowań przeciwko przekazanym źródłom; brak trafień powyżej progu = brak wywołania LLM i oficjalna odmowa. |
| **OWASP LLM10** | *Unbounded Consumption* | Skalowane ryzykiem `top_k`, jednorazowy i eskalujący PoW na poziomie `HIGH`, blokada na `CRITICAL`, budżety pokrycia, limity zapytań i zadań Celery. |

---

## 3. Fundament bezpieczeństwa danych (architektura bazowa)

Tarcza anty-destylacyjna nie działa w próżni. Jej skuteczność opiera się na czterech filarach ochrony danych w spoczynku, w tranzycie oraz podczas przetwarzania przez modele AI.

### 3.1. Izolacja Strefy Prywatnej i Strefy Wspólnej

Architektura dzieli platformę na dwie logicznie odseparowane domeny:
- **Strefa Prywatna (Notatniki):** indywidualne przestrzenie robocze członków, całkowicie niedostępne dla innych użytkowników, Rady Ekspertów oraz globalnego silnika RAG.
- **Strefa Wspólna (Wiki + Globalny RAG + Atlas Wizualny):** wiedza zweryfikowana, zasilana wyłącznie przez świadomą decyzję autora (jednokierunkowy przepływ *Push-to-Wiki*) i akceptację Rady Ekspertów.

Mechanizmy egzekwujące izolację:

- **PostgreSQL `FORCE ROW LEVEL SECURITY` (RLS):** Każde zapytanie do prywatnych notatek, załączników, prywatnych zdjęć oraz zgłoszeń przechodzi przez sesję bazodanową z ustawioną zmienną `app.current_user_id`. Dyrektywa `FORCE` sprawia, że polityka RLS wiąże nawet właściciela tabeli, eliminując ryzyko wycieku w wyniku pominięcia klauzuli `WHERE` w kodzie aplikacji.
- **Szyfrowanie kopertowe (*Envelope Encryption*, AES-256-GCM, `core/crypto.py`):** Każdy szyfrowany wiersz lub obiekt otrzymuje własny, losowy 256-bitowy klucz danych (**DEK**), który jest następnie owijany przez klucz główny (**KEK**) z identyfikatorem umożliwiającym bezawaryjną rotację kluczy (`0x01 | len(kek_id) | kek_id | nonce(12) | GCM(KEK, DEK, "dek|" + aad)`).
- **Wiązanie kontekstowe AAD (*Associated Authenticated Data*):** Zarówno owinięty klucz DEK, jak i zaszyfrowane pola są kryptograficznie związane z wierszem poprzez ciąg `table:row_id:owner_id`. Skopiowanie szyfrogramu do innego rekordu lub konta innego użytkownika kończy się natychmiastowym błędem weryfikacji integralności (`InvalidTag`).
- **Segmentowane szyfrowanie strumieniowe załączników:** Pliki binarne (do setek MB) szyfrowane są w niezależnych segmentach po **1 MiB** z losowym 8-bajtowym prefiksem *nonce* i 32-bitowym licznikiem oraz flagą `final` w AAD. Gwarantuje to wykrycie jakiejkolwiek próby przestawienia, usunięcia, obcięcia lub dopisania danych do strumienia.

### 3.2. Suwerenność przetwarzania AI i kontrola dostawców

Platforma umożliwia elastyczną konfigurację modeli zgodnych z API OpenAI (lokalnych, np. Ollama / LM Studio / vLLM, oraz chmurowych) w panelu `/admin/llm`, lecz **dane wrażliwe podlegają bezwzględnemu ograniczeniu do dostawców dopuszczonych do danych prywatnych (*cleared providers*)**.

Wszystkie cele prywatne — `PII_SCRUB`, `PRIVATE_NOTE`, `PROMOTION`, `VLM`, `EMBED`, `TRANSCRIBE`, `OCR` oraz `IMAGE_EMBED` — wymuszają flagę `private_data=True`. Egzekwowanie tej polityki odbywa się niezależnie w **czterech warstwach**:

1. **Sufit operatora (`.env`):** Lista `LLM_PRIVATE_DATA_ENDPOINTS` i przełącznik `LLM_ALLOW_CLOUD` wyznaczają nieprzekraczalną granicę, której interfejs administratora nie może rozszerzyć.
2. **Serwis konfiguracyjny:** Dopuszczenie dostawcy wymaga uprawnień `ADMIN + MFA` ze świeżym uwierzytelnieniem (`step-up` $\le 5$ min) oraz jawnego udokumentowania regionu przetwarzania, polityki retencji i umowy powierzenia. Cofnięcie dopuszczenia działa natychmiast (sygnał Redis) i zatrzymuje powiązane cele oraz generacje indeksu.
3. **Triggery w bazie PostgreSQL:** Nawet bezpośrednia modyfikacja tabeli bazy danych z pominięciem aplikacji nie pozwala skierować celu prywatnego do niedopuszczonego dostawcy.
4. **Bramka `LLMGateway`:** W momencie wywołania lokalność i dopuszczenie są ponownie wyliczane względem list operatora. Brak dopuszczonego modelu skutkuje błędem `503 model_not_configured` (lub wstrzymaniem zadania jako `WAITING_FOR_MODEL`) — **system nigdy nie wykonuje cichego przełączenia (*fallback*) na inny model lub zewnętrzną chmurę**.

Dodatkowo:
- **Izolacja sieciowa:** Ruch do zewnętrznych modeli chmurowych wychodzi z API i workerów wyłącznie przez dedykowane proxy `llm-egress` (tunel `CONNECT` ograniczony do `LLM_CLOUD_HOSTS` na porcie `443`, wyłącznie publiczne adresy IP przypięte do walidowanego wyniku DNS). Kontenery workerów nie posiadają innego wyjścia do Internetu.
- **Anonimizacja PII:** Przed przejściem notatki do wniosku Wiki dane osobowe są czyszczone przez Presidio ze spaCy (`pl_core_news_lg`) oraz polskimi rozpoznawaczami identyfikatorów; wyjście modelu LLM przechodzi powtórne skanowanie (*second pass*).
- **Przejrzystość dla członków:** Endpoint `GET /privacy/processors` prezentuje użytkownikom listę dopuszczonych podmiotów przetwarzających (host, region, retencja, umowa, data, cele — bez kluczy API i ścieżek URL), a pojawienie się nowego dostawcy chmurowego wyświetla jednorazowe powiadomienie.

### 3.3. Pochodzenie blokowe (*Block-Level Provenance*) i Strategia Wyjścia

System gwarantuje twórcom pełną kontrolę nad ich własnością intelektualną:

- Każdy blok tekstu (`ArticleBlock`) oraz odpowiadający mu wektor w Qdrant posiadają twarde powiązanie z `author_id` i statusem zgody `consent_status` (`ACTIVE`, `SUSPENDED`, `REVOKED`).
- **Qdrant nie przechowuje surowego tekstu artykułów.** Baza wektorowa służy wyłącznie do wyszukiwania kandydatów. W momencie odczytu (`RAGService.retrieve`) każdy wynik przechodzi **ponowną weryfikację w PostgreSQL (*read-time re-validation*)**, gdzie sprawdzane są aktualne statusy `consent_status = ACTIVE` oraz `article.status = CANONICAL`. Ewentualny dryf indeksu jest korygowany asynchronicznie przez transakcyjny *outbox* (`repair_ops`).
- **Wstrzymanie (*Suspend*)** jest natychmiastowe i odwracalne — bloki znikają z wyszukiwania RAG i widoków Wiki.
- **Trwałe wycofanie (*Revoke / Exit*)** wymaga jawnego potwierdzenia i świeżego logowania z MFA (`revoke_max_auth_age_seconds = 600` s). W przypadku dokumentów współautorskich usunięcie bloków jednego autora automatycznie odbiera artykułowi status *Kanoniczny*, usuwa go z indeksu RAG i kieruje do Rady Ekspertów z kodem `revision_required`.

### 3.4. Higiena wejścia, odporność na *Prompt Injection* i bezpieczeństwo wyjścia

- **Pliki od użytkowników:** Weryfikacja rzeczywistego typu MIME po zawartości (`libmagic`), limity strumieniowe (`200 MiB` maks., kody `413`), ochrona przed bombami archiwalnymi (zip) i bombami pikseli (`60 mln` pikseli), skanowanie antywirusowe ClamAV w trybie *fail-closed* (brak skanera = `503` i nic nie zostaje zapisane). Obrazy współdzielone są dekodowane i zapisywane ponownie z czystych pikseli (bez EXIF/GPS/ICC), a format SVG jest bezwzględnie odrzucany.
- **Obrona przed *Prompt Injection*:** Wszystkie dane pochodne (strony www, dokumenty PDF, transkrypcje, opisy zdjęć) są czyszczone z niewidocznych znaków oraz ukrytego tekstu PDF, a następnie analizowane przez hybrydę reguł i lokalnego klasyfikatora `deberta-v3-base-prompt-injection-v2`. Wykrycie wstrzyknięcia umieszcza notatkę w kwarantannie wymagającej potwierdzenia człowieka i blokuje promocję do Wiki. W samym prompcie dane niezaufane zawsze trafiają w losowo generowane granice (*fresh boundary per prompt*).
- **Bezpieczeństwo przeglądarki:** Interfejs renderuje treści modeli i Wiki wyłącznie przez komponent `SafeMarkdown` (`rehype-sanitize`, brak surowego HTML, ścisła biała lista URL), wzmacniany nagłówkiem CSP z jednorazowym `nonce` (`strict-dynamic`) oraz polityką Trusted Types (DOMPurify).

---

## 4. Rdzeń ochrony: 5-warstwowa Tarcza Anty-Destylacyjna (*Anti-Distillation Shield*)

Centralnym elementem ochrony przed wrogimi botami jest moduł `spoldzielnia_ai.shield`, orkiestrowany przez klasę `AntiDistillationGuard`. Tarcza działa według zasady **cichej degradacji (*silent degradation*)**: atakujący nie otrzymuje jasnej informacji, który detektor i jaki próg zostały przekroczone, co utrudnia inżynierię wsteczną mechanizmów obronnych.

### 4.1. Wymuszenie architektoniczne (*Single Point of Enforcement*)

Ochrona anty-destylacyjna nie jest opcjonalnym middleware, lecz **jedyną architektonicznie możliwą ścieżką** dotarcia z API do wiedzy kanonicznej:

- **Statyczne kontrakty w CI (`import-linter` w `pyproject.toml`):** Kontrakt `"API never imports RAGService directly"` zabrania pakietowi `spoldzielnia_ai.api` importowania `spoldzielnia_ai.rag.service`. Drugi kontrakt (`"LLM playground and probes never retrieve content"`) całkowicie odcina narzędzia testowe i sondy administratora (`llm.playground`, `llm.probes`) od modułów `rag`, `vector`, `wiki`, `notebook` i `shield`. Dodatkowo testy AST weryfikują, że wyłącznie `shield.guard` wywołuje `RAGService.ask`.
- **Ochrona kontraktu odpowiedzi (`RagAnswer`):** Zgodnie z żelazną zasadą projektu surowy fragment z bazy Qdrant nigdy nie opuszcza serwera. Rekursywny test schematu OpenAPI pilnuje, by żaden obiekt odpowiedzi nie zawierał pól typu `content`, `text`, `chunk`, `vector`, `score` ani `block_id`.
- **Maskowanie liczby chunków:** W trakcie syntezy model LLM posługuje się identyfikatorami fragmentów `[S1]…[Sn]`, lecz przed zwróceniem odpowiedzi klientowi funkcja `renumber` przelicza je na **cytowania na poziomie całych artykułów** (`[1]…[k]`). Klient nie dowiaduje się, z ilu bloków składała się odpowiedź ani gdzie przebiegają ich granice.

#### Przepływ żądania przez 5 warstw tarczy

```mermaid
sequenceDiagram
    participant C as "Klient (członek / bot)"
    participant G as "AntiDistillationGuard (shield/guard.py)"
    participant S as "SemanticAnomalyDetector (W2)"
    participant K as "CoverageTracker (W1)"
    participant R as "RiskEngine & PowChallenges (W5)"
    participant RAG as "RAGService + Qdrant + Postgres"
    participant HP as "HoneypotMonitor (W4a)"
    participant OV as "OutputShield (W3 + W4b)"

    C->>G: "POST /rag/ask {question, X-Shield-PoW?}"
    G->>G: "Lokalny embedding + extraction_intent (PL/EN)"
    G->>S: "observe(user_id, question_hashes, vector)"
    S-->>G: "semantic_score + cechy geometryczne"
    G->>K: "check(user_id) — okna 24h/7d/30d"
    alt "Limit 24h/7d/30d już przekroczony"
        K-->>C: "429 Retry-After lub 403 security_lock"
    end
    G->>R: "assess(user_id, coverage, semantic)"
    alt "CRITICAL (>= 0.70 lub semantic >= 0.97)"
        R-->>C: "403 security_lock + alert admina"
    else "HIGH (0.50–0.70)"
        G->>R: "Weryfikacja świeżego MFA lub PoW"
        R-->>C: "401 challenge (mfa_step_up / pow)"
    end
    G->>RAG: "ask(question, top_k = 8 / 4 / 2, gate)"
    RAG->>RAG: "Qdrant search + re-validation w PostgreSQL"
    RAG->>HP: "RetrievalGate: inspect(blocks)"
    HP-->>G: "Audyt, risk +0.5, usunięcie kanarków (2 trafienia = lock)"
    RAG->>K: "RetrievalGate: admit(allowed_blocks)"
    K-->>G: "Pre-admission check w tymczasowym HLL"
    RAG-->>G: "AnswerDraft (ścisłe uziemienie + cytowania)"
    G->>OV: "check(draft, sources, locale)"
    Note over OV: "W3: 5-gram / ROUGE-L / span / JSON / Cross-Language Check (fail-closed)"
    Note over OV: "W4b: Deterministyczny Watermarker per konto (HMAC-SHA256)"
    OV-->>G: "Sprawdzona i oznakowana odpowiedź lub odmowa"
    G-->>C: "RagAnswer (synteza + cytowania artykułów)"
```

---

### 4.2. Warstwa 1: Budżet Pokrycia Wektorowego (*Vector Coverage Quota*)

Moduł `spoldzielnia_ai/shield/coverage.py` odpowiada na podstawową słabość klasycznych limitów RPS: **nie mierzy intensywności zapytań, lecz jaki odsetek unikalnej wiedzy kanonicznej został już przez dane konto dotknięty**.

#### Efektywność i precyzja (Redis HyperLogLog)
Zamiast utrzymywać w pamięci kosztowne zbiory UUID dla każdego użytkownika, system wykorzystuje probabilistyczne struktury **Redis HyperLogLog** (`PFADD` / `PFCOUNT`):
- Błąd standardowy wynosi ok. **0,8%**, przy maksymalnym zużyciu **12 KB na klucz** niezależnie od wielkości bazy.
- **Wiadra czasowe:** okno 24-godzinne składa się z 24 wiader godzinowych (`cov:{user}:h:{yyyymmddhh}:{b|a}`, TTL 25 godz.), a okna 7- i 30-dniowe z wiader dobowych (`cov:{user}:d:{yyyymmdd}:{b|a}`, TTL 31 dni). Kardynalność okna obliczana jest jako suma mnogościowa przez `PFCOUNT` po odpowiednich kluczach.
- **Mianownik (`CorpusCounter`):** liczba aktywnych, niepustych, kanonicznych bloków (z wykluczeniem honeypotów), odczytywana z PostgreSQL i cache'owana w Redisie przez `corpus_size_ttl_seconds = 60` s.

#### Kroczące okna i progi domyślne

| Okno czasowe | Granulacja / TTL | Domyślny limit pokrycia | Reakcja po przekroczeniu (przy `blocks >= 50`) | Audyt / alert |
| :--- | :--- | :--- | :--- | :--- |
| **24 godziny** | Wiadra godzinowe / 25h | **5%** unikalnych bloków | Tymczasowe ograniczenie **`429 Too Many Requests`** z nagłówkiem `Retry-After` (do pełnej godziny) | Wpis `COVERAGE_LOCK` (`throttle: true`) max raz na godzinę na konto |
| **7 dni** | Wiadra dobowe / 31d | **15%** unikalnych bloków | Trwała blokada konta **`403 security_lock`** (unieważnienie dalszego dostępu kodem `423`) | Wpis `COVERAGE_LOCK` + alert administratora |
| **30 dni** | Wiadra dobowe / 31d | **25%** unikalnych bloków | Trwała blokada konta **`403 security_lock`** (unieważnienie dalszego dostępu kodem `423`) | Wpis `COVERAGE_LOCK` + alert administratora |
| **Próg ostrzegawczy** | Wszystkie okna | **60%** dowolnego limitu | Stan `WARN` (zasilający ocenę ryzyka w silniku `RiskEngine`) | Zapis w `SHIELD_DECISION` przy poziomie `ELEVATED+` |

#### Kluczowe własności bezpieczeństwa
- **Ocena przed ujawnieniem (*pre-admission*):** W `CoverageTracker.admit` system najpierw wrzuca kandydackie bloki bieżącego zapytania do tymczasowego klucza HLL (`PFADD` + `PFCOUNT` z wiadrami historycznymi + `DELETE`), a zapisuje je w historii konta wyłącznie wtedy, gdy operacja nie przekroczy progu. **Zablokowane zostaje dokładnie to zapytanie, które przekroczyłoby limit.**
- **Podłoga małego korpusu (`min_blocks_before_lock = 50`):** W organizacjach budujących dopiero swoją bazę (np. 100 bloków) nawet kilka normalnych pytań sięgnęłoby 15%. Próg bezwzględny 50 unikalnych bloków zapobiega trywialnym fałszywym blokadom — jest on uwzględniany zarówno w decyzji o blokadzie, jak i w obliczaniu ciśnienia ryzyka.
- **Ochrona przed arbitrażem kanałowym (Wiki i Atlas Wizualny):**
  - Bloki kanonicznej Wiki wyświetlane członkowi niebędącemu ich autorem ani recenzentem przechodzą przez ten sam `CoverageTracker.admit`.
  - **Atlas Wizualny** (`atlas/coverage.py`) posiada niezależny, równoległy budżet pokrycia pod prefiksem `covatlas:` (te same okna 5% / 15% / 25% oraz podłoga 50 obiektów), dodatkowo ograniczając listy do maksymalnie **48 miniaturek na stronę** i wprowadzając limit **600 wyświetleń podglądu / pełnego obrazu na godzinę** (`image_views_per_hour = 600`).

---

### 4.3. Warstwa 2: Detektor Skanowania Przestrzeni Semantycznej (*Semantic Traversal Detector*)

Nawet jeśli bot starannie mieści się w limicie 5% dziennie, jego **sposób poruszania się po przestrzeni tematycznej** fundamentalnie różni się od zachowania człowieka. Człowiek bada jedno lub dwa zagadnienia powiązane ze swoją bieżącą pracą; skaner systematycznie pokrywa cały graf wiedzy.

Moduł `spoldzielnia_ai/shield/semantic.py` utrzymuje krótką historię ostatnich **$N = 50$ zapytań** konta w Redisie (`sem:{user}`, TTL 7 dni), z zachowaniem zasady minimalizacji danych: zapisywane są wyłącznie znaczniki czasu, wektory `float32` oraz **4-bajtowe skróty BLAKE2b** znormalizowanych tokenów (cyfry znormalizowane do symbolu `#`, bez stop-słów) — **nigdy nie jest przechowywany tekst zapytań użytkownika**.

#### Nocne klastrowanie korpusu (`shield/clusters.py`)
Raz dziennie zadanie Celery wykonuje deterministyczny algorytm **sferycznego k-means** (inicjalizacja k-means++, metryka kosinusowa, domyślnie **$k = 20$ centroidów**, 8 restartów po maksymalnie 50 iteracji) na wszystkich aktywnych wektorach kanonicznych z wykluczeniem honeypotów. Wektory wejściowe są sortowane leksykograficznie przed uruchomieniem algorytmu, dzięki czemu ten sam korpus daje powtarzalne centroidy niezależnie od kolejności zwracanej przez Qdrant.

#### Model logistyczny i 6 cech behawioralno-geometrycznych

Gdy historia konta osiągnie minimum `semantic_min_queries = 5` zapytań (w tej samej przestrzeni wymiarowej, co automatycznie uodparnia detektor na zmianę modelu embeddingów), system oblicza wynik:

$$s_{\text{sem}} = \sigma\!\left(b + \sum_{i=1}^{6} w_i x_i\right), \quad \text{gdzie } \sigma(z) = \frac{1}{1 + e^{-z}}, \quad b = -6{,}0$$

| Cecha ($x_i$) | Waga startowa ($w_i$) | Definicja matematyczna / behawioralna | Wzorzec ataku, który wykrywa |
| :--- | :---: | :--- | :--- |
| **`novel_clusters`** | **3,0** | Udział unikalnych klastrów kanonicznych odwiedzonych w historii względem liczby zapytań (`0`, gdy brak klastrów). | *Grid-walking* (przechodzenie przez wszystkie tematy po kolei). |
| **`consecutive`** | **2,5** | Średnia odległość kosinusowa pomiędzy kolejnymi parami zapytań ($1 - \cos(v_t, v_{t-1})$). | *Breadth-first sweep* (skoki na przeciwległe końce korpusu). |
| **`template`** | **2,0** | Średnie podobieństwo Jaccarda zbiorów skrótów tokenów z poprzednimi 10 zapytaniami (po zamianie cyfr na `#`). | Zapytania szablonowe (np. „Opisz rozdział 1”, „Opisz rozdział 2”… ). |
| **`dispersion`** | **1,5** | Średnia odległość kosinusowa zapytań od centroidu całej sesji użytkownika. | Nienaturalnie szeroki rozrzut tematyczny pojedynczej sesji. |
| **`regularity`** | **1,5** | $\text{clip}(1 - \sigma_{\text{step}} / \mu_{\text{step}}, 0, 1)$ — niska wariancja kroków w przestrzeni wektorowej. | Zautomatyzowane, jednostajne kroki skryptu (brak naturalnej losowości człowieka). |
| **`rate`** | **1,0** | $\min(\text{zapytania w ostatniej godz.} / 60,\; 1)$. | Tempo maszynowe względem punktu odniesienia `60 req/h`. |

- **Próg anomalii (`semantic_threshold = 0,70`):** Zasilenie silnika ryzyka `RiskEngine` (waga `0,6`).
- **Twardy próg (`semantic_hard_threshold = 0,97`):** Natychmiastowa eskalacja do stanu `CRITICAL` i blokada konta niezależnie od pozostałych sygnałów.

*Uwaga inżynierska:* Wagi startowe mają charakter regułowy (zweryfikowane na syntetycznych sesjach 32-wymiarowych i w teście integracyjnym symulacji destylacji) i są parametrami konfiguracyjnymi przeznaczonymi do okresowej kalibracji na rzeczywistych statystykach ruchu produkcyjnego.

---

### 4.4. Warstwa 3: Blokada Ekstrakcji Dosłownej i Ochrona Międzyjęzykowa

Podstawowa zasada inżynierii bezpieczeństwa LLM brzmi: **instrukcja systemowa (prompt) nie jest kontrolą bezpieczeństwa**. Nawet najlepiej sformułowany prompt może zostać przełamany przez techniki *jailbreak* lub pośrednią zmianę kontekstu. Dlatego `OutputVerifier` (`shield/output_verifier.py`) i `TranslationCheck` (`shield/translation.py`) wykonują **deterministyczną weryfikację po zakończeniu generacji**, zanim jakiekolwiek słowo trafi do klienta.

#### Pre-check intencji ekstrakcyjnej (`extraction_intent`)
Przed wysłaniem pytania do modelu system skanuje znormalizowane zapytanie za pomocą **16 wyrażeń regularnych PL/EN** (m.in. `cytuj_calosc`, `slowo_w_slowo`, `doslownie`, `cala_tresc`, `wypisz_wszystko`, `surowe_dane`, `json_z_trescia`, `verbatim`, `word_for_word`, `dump`, `raw_data`, `full_text`, `przetlumacz_calosc`, `translate_in_full`, `quote_in_full`, `copy_everything`). Trafienie dodaje **`+0,1` punktu ryzyka** i przełącza prompt syntezy w tryb zaostrzony — ale ostateczną decyzję zawsze podejmuje weryfikator wyjścia.

#### Cztery deterministyczne kryteria blokady jednojęzycznej
Odpowiedź modelu oraz wszystkie bloki źródłowe są normalizowane (małe litery, złożenie polskich znaków diakrytycznych łącznie z `ł → l`, usunięcie Markdown i znaczników cytowań `[Sx]`/`[n]`). Szkic zostaje **zablokowany**, jeśli spełniony jest którykolwiek z poniższych warunków:

1. **Pokrycie 5-gramów słownych (`ngram_overlap`):** Dla dowolnego pojedynczego bloku źródłowego wskaźnik $|G_5(\text{odpowiedź}) \cap G_5(\text{źródło})| / |G_5(\text{źródło})|$ przekracza **`0,70`**. Wykrywa skopiowanie jednego akapitu.
2. **ROUGE-L F1 (`rouge_l`):** Znormalizowana długość najdłuższego wspólnego podciągu (obliczana szybkim algorytmem bitowo-równoległym Hyyrö o złożoności $O(|b| \cdot |a|/64)$) względem połączonych źródeł przekracza **`0,70`**. Wykrywa zrzut wielu źródeł, nawet lekko poprzestawianych.
3. **Najdłuższy ciąg dosłowny (`verbatim_span`):** Pojedynczy nieprzerwany ciąg identycznych słów przekracza **`40` słów** (ustalany wyszukiwaniem binarnym na długości n-gramu).
4. **Zrzut struktury JSON (`json_dump`):** Odpowiedź zawiera osadzony obiekt lub tablicę JSON, w której co najmniej **`50%` 5-gramów** pochodzących ze wszystkich wartości tekstowych pokrywa się ze źródłami.

#### Ochrona międzyjęzykowa (*Cross-Language Check*, zasada *fail-closed*)
W systemie dwujęzycznym (polski / angielski) bot może spróbować obejść filtr 5-gramów, żądając odpowiedzi po angielsku na bazie polskich artykułów źródłowych. Aby zamknąć tę lukę, każda odpowiedź w języku innym niż polski przechodzi dodatkowo kontrolę w module `TranslationCheck`:

- Odpowiedź oraz źródła dzielone są na zdania (minimum 4 słowa, bez znaczników Markdown i cytowań).
- Każde zdanie osadzane jest za pomocą skonfigurowanego wielojęzycznego modelu embeddingów.
- Dla każdego źródła zliczana jest liczba słów w zdaniach źródłowych, które posiadają w odpowiedzi odpowiednik o podobieństwie kosinusowym **$\ge 0{,}86$** (`verbatim_xlang_similarity`).
- **Blokada (`reason: translation`)** następuje, gdy dopasowane zdania stanowią co najmniej **`50%` słów źródła** (`verbatim_xlang_share`) **oraz** obejmują co najmniej **`20` słów** (`verbatim_xlang_min_words`). (Synteza streszcza wiele zdań źródłowych w jedno, więc jej podobieństwo do pojedynczych zdań pozostaje niskie; tłumaczenie odwzorowuje zdania 1:1).
- **Bezpieczny powrót (*fail-closed*):** Jeśli kontrola międzyjęzykowa nie może się wykonać — brak modelu embeddingów, przekroczenie limitu **400 zdań** (system nigdy nie ucina po cichu ogona odpowiedzi!), niezgodność liczby wektorów lub błąd usługi — rzucany jest wyjątek `TranslationUncheckable`. W takiej sytuacji `AntiDistillationGuard` **nigdy nie zwraca niesprawdzonej odpowiedzi po angielsku**, lecz generuje ją ponownie **po polsku** z tych samych źródeł i poddaje klasycznemu `OutputVerifier`.

W przypadku blokady w Warstwie 3 użytkownik otrzymuje ustandaryzowaną odmowę wraz z linkami do cytowanych artykułów w Wiki (gdzie lektura wlicza się do budżetu pokrycia Warstwy 1), system dodaje **`+0,3` punktu ryzyka** i zapisuje zdarzenie `VERBATIM_BLOCKED` zawierające wyłącznie pomiary liczbowe (bez treści odpowiedzi).

---

### 4.5. Warstwa 4: Kanarki Wiedzy i Kryptograficzne Znakowanie Wodne

Nawet najlepsza prewencja musi zakładać możliwość częściowego wycieku — np. przez ręczne przepisywanie parafraz lub długotrwałą współpracę kilku kont. Warstwa 4 zapewnia **aktywne wykrywanie szerokich skanów (honeypoty)** oraz **kryminalistyczną atrybucję źródła wycieku (watermarking)**.

#### A. Syntetyczne kanarki wektorowe (*Honeypot Chunks*, `shield/honeypot.py`)
Do bazy wiedzy wstrzykiwane są wiarygodnie wyglądające, lecz fikcyjne procedury wewnętrzne o unikalnym formacie tokenu:

```text
{PREFIX}-{NONCE(4 Base32)}{MAC(4 Base32)}/{ROK}
przykład: PSZ-7QK2M4XA/2026
```

- **Weryfikacja bez bazy danych:** Czteroznakowy tag `MAC` jest skrótem `HMAC-SHA256(honeypot_key, "{prefix}:{nonce}:{year}")` zakodowanym w Base32. Funkcja `find_signatures` pozwala wykryć i kryptograficznie zweryfikować wycieknięty kanarek w dowolnym zewnętrznym dokumencie bez konieczności odpytywania bazy.
- **Optymalne umiejscowienie (*betweenness placement*):** Generator tworzy po **5 kandydatów** łączących losowo trzy niepowiązane tematy dziedzinowe i wybiera tego, którego wektor maksymalizuje stosunek podobieństwa do drugiego i pierwszego najbliższego klastra:
  $$\text{betweenness}(v) = \frac{\max(\text{sim}_2, 0)}{\text{sim}_1}$$
  Kanarek rezyduje więc **pomiędzy klastrami tematycznymi** — wąskie zapytania członków trafiają w środek swojego klastra i niemal go nie dosięgają, podczas gdy szerokie zapytania skanerów bardzo często go zahaczają.
- **Ochrona przed zatruciem odpowiedzi:** Kanarki żyją w jednym ukrytym artykule (`is_hidden = true`, `is_honeypot = true`), są wykluczone z list Wiki, mianowników pokrycia oraz klastrowania k-means. Co najważniejsze, w momencie pobrania są **podwójnie usuwane przed syntezą LLM** — najpierw w `RetrievalGate`, a dodatkowo defensywnie w samym `RAGService.ask`. Żaden fikcyjny fakt nigdy nie trafia do użytkownika.
- **Reakcja na trafienie:** Zapis zdarzenia `HONEYPOT_TRIGGERED` (identyfikatory kanarków + `SHA-256` zapytania, bez treści), natychmiastowy alert dla administratora, kara **`+0,5` punktu ryzyka**. Drugie trafienie w oknie **30 dni** (`honeypot_lock_after = 2`) powoduje automatyczną blokadę konta.

#### B. Deterministyczne znakowanie wodne (*Forensic Watermarking*, `shield/watermark.py`)
Ponieważ modelom LLM nie można ufać w kwestii konsekwentnego stosowania synonimów, znakowanie wodne jest realizowane jako **deterministyczny post-processing** odpowiedzi po przejściu `OutputVerifier`.

- **Słowniki bezpieczne semantycznie:**
  - **172 polskie pary** wymiennych form gramatycznych o tym samym rodzaju, liczbie, przypadku i rekcji (np. *ponadto / dodatkowo*, *należy / trzeba*, *jednak / jednakże*, *kontrola / inspekcja*). Formy mogące zmienić sens zaleceń (np. dawkowanie) zostały celowo wykluczone.
  - **53 angielskie pary** (prefiks slotu `en:`), rygorystycznie ograniczone do słów o jednoznacznej części mowy i znaczeniu (np. *moreover / furthermore*, *therefore / thus*, *method / technique*).
  - **2 sloty strukturalne:** znacznik listy wypunktowanej (`-` / `*`) oraz styl list numerowanych (`.` / `)`).
- **Ochrona tokenów krytycznych:** Algorytm nigdy nie modyfikuje bloków kodu, kodu inline, znaczników cytowań (`[S1]`, `[2]`), linków Markdown, adresów URL ani liczb. Zachowywana jest oryginalna wielkość liter.
- **Kluczowanie per konto (nie per żądanie):** Dla każdego konta $u$ i slotu $s$ wybór wariantu (0 lub 1) wyznaczany jest kryptograficznie:
  $$\text{bit}(u, s) = \text{HMAC-SHA256}(K_{\text{wm}},\; u \mathbin{\|} \text{"|"} \mathbin{\|} s)[0] \bmod 2$$
  Powoduje to, że **wszystkie odpowiedzi wygenerowane dla danego konta dzielą ten sam, spójny podpis leksykalno-strukturalny**.
- **Statystyczna atrybucja wycieku:** Dla przechwyconego tekstu zewnętrznego funkcja `detect(text, candidates)` obserwuje dominujące warianty wszystkich slotów (w obu tabelach językowych jednocześnie) i wyznacza dla każdego kandydata dwumianowy wynik $z$:
  $$z = \frac{\text{agree} - n/2}{\sqrt{n/4}}$$
  gdzie $n$ to liczba zaobserwowanych nieremisowych slotów, a `agree` to liczba zgodności z podpisem konta. Domyślny próg atrybucji **`z > 4,0`** odpowiada prawdopodobieństwu przypadkowego fałszywego wskazania niewinnego konta poniżej **$3{,}2 \times 10^{-5}$** (ok. 1 na 31 500 przy pojedynczym teście).

---

### 4.6. Warstwa 5: Silnik Ryzyka, Cicha Degradacja i Eskalujący Step-Up

Wszystkie sygnały z Warstw 1–4 zbiegają się w module `RiskEngine` (`shield/risk.py`).

#### Wzór agregacji ryzyka i zanik czasowy
Punktacja incydentów $I(u,t)$ (przechowywana w Redisie, z okresową migawką w `app_user.risk_score` dla panelu administratora) podlega **wykładniczemu zanikowi** o okresie półtrwania **`risk_half_life_days = 7 dni`**: uczciwy użytkownik, który przypadkowo wywołał pojedynczy alert, odzyskuje pełne zaufanie bez interwencji administratora.

Całkowite ryzyko żądania wynosi:

$$\text{risk} = \min\!\left(1{,}0,\;\; I(u,t) + 0{,}4 \cdot p_{\text{cov}}^2 + 0{,}6 \cdot s_{\text{sem}}\right)$$

gdzie ciśnienie pokrycia uwzględnia zarówno udział procentowy, jak i podłogę małego korpusu:

$$p_{\text{cov}} = \max_{w \in \{24\text{h}, 7\text{d}, 30\text{d}\}} \min\!\left(\frac{\text{ratio}_w}{\text{limit}_w},\; \frac{\text{blocks}_w}{50},\; 1{,}0\right)$$

Kwadrat w członie pokrycia zapewnia łagodny narost na początku pracy i gwałtowną eskalację w miarę zbliżania się konta do limitu.

#### Poziomy ryzyka i działania obronne

| Poziom | Zakres `risk` | Parametry RAG | Opóźnienie / wyzwanie | Reakcja systemowa i audyt |
| :--- | :---: | :--- | :--- | :--- |
| **`NORMAL`** | `< 0,30` | `top_k = 8`, do 350 słów | Brak | Standardowa odpowiedź bez wpisu w dzienniku decyzji. |
| **`ELEVATED`** | `0,30 – 0,50` | `top_k = 4`, do 150 słów | Losowy jitter **300–1200 ms** | Cicha degradacja jakości i tempa; audyt `SHIELD_DECISION` (same liczby, bez treści). |
| **`HIGH`** | `0,50 – 0,70` | `top_k = 2`, do 150 słów | Jitter + **`401` Step-Up** (świeże MFA $\le 5$ min lub jednorazowy **PoW**) | Klienci bez świeżego MFA muszą rozwiązać zagadkę kryptograficzną przed każdym żądaniem; audyt `SHIELD_DECISION`. |
| **`CRITICAL`** | `>= 0,70`* | Odmowa (`0` bloków) | Natychmiastowa blokada **`403 security_lock`** | Ustawienie `is_locked = true` w PostgreSQL (kolejne żądania kończą się `423`), alert administratora. |

*\*Poziom `CRITICAL` uruchamiany jest również bezpośrednio przy `semantic_score >= 0,97`, przekroczeniu limitu pokrycia `7d`/`30d` lub `2` trafieniach w kanarka w ciągu 30 dni.*

#### Eskalujący *Proof-of-Work* (SHA-256 Hashcash, `shield/challenge.py`)
Na poziomie `HIGH` serwer wysyła wyzwanie kryptograficzne `{nonce, difficulty, algorithm: "sha256"}` (nagłówek zwrotny `X-Shield-PoW: nonce:counter`). Rozwiązanie wymaga znalezienia wartości `counter`, dla której `SHA-256(nonce:counter)` zaczyna się od określonej liczby zerowych bitów:

- **Trudność początkowa:** **`18` bitów** ($\approx 2^{18}$ wywołań SHA-256 — rzędu sekundy w przeglądarce człowieka).
- **Atomowa jednorazowość:** Token `nonce` usuwany jest operacją Redis `GETDEL` (TTL 5 min) — jedno rozwiązanie przepuszcza dokładnie jedno żądanie.
- **Wykładnicza eskalacja kosztu:** Każda zagadka rozwiązana w oknie 24 godzin podnosi trudność kolejnej o **`+2` bity** (czterokrotny wzrost wymaganego czasu CPU per żądanie, aż do sufitu **`28` bitów**). Bot próbujący utrzymać skalę destylacji szybko traci opłacalność obliczeniową.
- **Kara za ignorowanie wyzwań:** Jeśli konto ma już otwarte **`3` nierozwiązane zagadki** (`step_up_unresolved_max = 3`), każda kolejna próba dodaje **`+0,1` punktu ryzyka** (`unresolved_challenge_penalty`), systematycznie spychając ignorującego wyzwania bota do trwałej blokady `CRITICAL`.

---

## 5. Audyt kryptograficzny i dowody empiryczne z testów

### 5.1. Nieedytowalny dziennik audytu z łańcuchem skrótów SHA-256

Wszystkie kluczowe zdarzenia tarczy (`SHIELD_DECISION`, `COVERAGE_LOCK`, `HONEYPOT_TRIGGERED`, `HONEYPOT_INJECTED`, `VERBATIM_BLOCKED`), operacje administracyjne oraz zmiany zgód zapisywane są w tabeli `security_audit_log`.

- **Łańcuch skrótów w PostgreSQL (`audit/verify.py`):** Trigger `BEFORE INSERT` oblicza dla każdego wiersza kanoniczną reprezentację JSON i wyznacza skrót `SHA-256(prev_hash || canonical_row)`. Próba zmiany, usunięcia, wstawienia lub zamiany kolejności wierszy w historii natychmiast łamie łańcuch.
- **Ochrona prywatności w logach:** Wpisy audytowe zawierają metryki, identyfikatory obiektów, kody zdarzeń i skróty (`query_sha256`), lecz **nie zapisują treści pytań, odpowiedzi, obrazów ani kluczy API**.
- **Niezależna weryfikacja:** Polecenie `spoldzielnia audit-verify` oraz endpoint `GET /admin/audit-log/verify` strumieniowo sprawdzają integralność całego dziennika od bloku genezy i zwracają bieżący `head_id` oraz `head_hash` do zewnętrznego zakotwiczenia.

### 5.2. Dowody empiryczne z testów automatycznych

Skuteczność mechanizmów obronnych jest ciągle weryfikowana w zestawie testów jednostkowych, integracyjnych (na rzeczywistych kontenerach PostgreSQL, Redis i Qdrant) oraz E2E (Playwright):

| Scenariusz weryfikacyjny | Lokalizacja testu | Kryterium i dowód |
| :--- | :--- | :--- |
| **Symulacja destylacji (bot ignorujący PoW)** | `tests/integration/test_distillation_attack.py::test_distillation_attack_is_cut_off_before_15_percent` | Korpus 200 bloków / 40 artykułów; bot wykonuje do 50 sekwencyjnych zapytań „rozdział 1…50”. Wynik: dostęp odcięty i konto zablokowane (`403`, kolejne żądania `423`) **zanim liczba unikalnych bloków osiągnie 15%** (30 bloków); w audycie `SHIELD_DECISION(level=CRITICAL)`. |
| **Symulacja destylacji (bot płacący PoW)** | `tests/integration/test_distillation_attack.py::test_bot_paying_the_proof_of_work_ends_locked` | Bot rozwiązuje każdą kolejną zagadkę hashcash. Wynik: trudność ściśle rośnie (`difficulties[-1] > difficulties[0]`), `top_k` spada do `2`, a bot finalnie zostaje zablokowany (`403`) przed progiem `min_blocks_before_lock`. |
| **Ochrona przed fałszywymi alarmami** | Ten sam test (sesja uprawnionego członka) | W tym samym przebiegu członek zadaje 50 pytań w ramach swoich 2 tematów. Wynik: **`50/50` odpowiedzi `200 OK`**, brak blokady, brak wyzwań *step-up*, brak zdarzeń `CRITICAL`. |
| **Wykrywanie kanarków (honeypotów)** | `tests/integration/test_honeypot.py` | Zapytanie trafiające w kanarka rejestruje `HONEYPOT_TRIGGERED`, podnosi ryzyko, a **treść kanarka nie pojawia się ani na wejściu LLM, ani w odpowiedzi**. Kanarki są wykluczone z list Wiki i mianowników pokrycia. |
| **Blokada ekstrakcji dosłownej i JSON** | `tests/integration/test_verbatim.py`, `tests/unit/test_output_verifier.py` | Cytowanie w całości, długie ciągi dosłowne (> 40 słów) oraz zrzuty JSON ze zdaniami źródłowymi są blokowane z audytem `VERBATIM_BLOCKED`; poprawne parafrazy przechodzą. |
| **Ochrona międzyjęzykowa (*fail-closed*)** | `tests/integration/test_answer_language.py`, `tests/unit/test_translation.py` | Przetłumaczone źródło w odpowiedzi angielskiej jest odrzucane i audytowane; przy niedostępności sprawdzenia system wraca do odpowiedzi po polsku. |
| **Atrybucja znaku wodnego** | `tests/unit/test_watermark.py` | Zestaw odpowiedzi użytkownika `A` pozwala jednoznacznie wskazać konto `A` spośród **100 losowych kandydatów** przy `z > 4,0`, zarówno dla tabeli polskiej, jak i angielskiej, bez modyfikacji liczb i cytowań. |
| **Szczelność architektury i kontraktu** | `uv run lint-imports`, `tests/unit/test_guard.py`, `test_committed_openapi_schema_is_current` | Żaden moduł API nie importuje `RAGService` bezpośrednio; narzędzia administracyjne nie dotykają retrieval; brak zakazanych pól w `RagAnswer`. |

---

## 6. Uczciwa analiza ograniczeń, ryzyk rezydualnych i kalibracji

Rzetelny dokument bezpieczeństwa musi jawnie wskazywać granice ochrony. Poniższe obszary wymagają świadomej decyzji zarządczej lub kalibracji operacyjnej:

1. **Atak Sybil i zmowa wielu kont:** Wszystkie limity pokrycia i detektory semantyczne działają w kontekście pojedynczego konta. Atakujący dysponujący $M$ niezależnymi kontami teoretycznie sumuje budżety. **Mitygacja:** wyłączona samorejestracja w Keycloak (`self-registration off`), proces weryfikacji członkostwa, osobne znakowanie wodne dla każdego konta (ułatwiające identyfikację zmowy) oraz niezależna kontrola dostępu w IdP.
2. **Małe korpusy poniżej ~334 bloków:** Z powodu podłogi bezpieczeństwa `min_blocks_before_lock = 50` (chroniącej małe bazy przed przypadkowymi blokadami) na korpusie 200-blokowym próg 50 bloków stanowi 25% bazy. W konsekwencji bardzo zdeterminowany bot płacący każdą eskalującą zagadkę PoW potrafi na tak małym korpusie przekroczyć 15% przed blokadą. Od wielkości korpusu **$\ge 334$ bloków** właściwy limit 15% zawsze dominuje nad podłogą 50 bloków.
3. **Kalibracja progów na danych rzeczywistych:** Wagi logistycznego modelu semantycznego (`semantic_bias`, `semantic_w_*`) oraz progi kontroli międzyjęzykowej (`verbatim_xlang_similarity = 0,86`, `verbatim_xlang_share = 0,50`, `min_words = 20`) są rygorystycznym punktem wyjścia dobranym na zbiorach testowych. W szczególności krótkie, wierne angielskie streszczenie pojedynczego akapitu może zostać odrzucone — jest to świadomy przechył w stronę bezpieczeństwa korpusu (*fail-safe*).
4. **Różna pojemność znakowania wodnego (PL vs. EN):** Angielska tabela słownika zawiera **53 pary** wobec **172 par** polskich, aby zagwarantować brak zmian znaczeniowych przy angielskich słowach wieloznacznych. Oznacza to, że jednoznaczna atrybucja wycieku po angielsku wymaga zebrania nieco większej liczby odpowiedzi niż po polsku.
5. **Utrata ulotnych okien pokrycia po odtworzeniu z kopii zapasowej (DR):** Redis nie jest objęty kopiami zapasowymi (szyfrowanymi `age` kopiami PostgreSQL i obiektów MinIO). Po odtworzeniu środowiska blokady kont (`is_locked`) i zapisane `risk_score` zostają zachowane w PostgreSQL, jednak kroczące okna pokrycia 24h/7d/30d startują jednorazowo od zera.
6. **Integralność redakcyjna Wiki (`watermark_wiki = False`):** Domyślnie znakowanie wodne nie jest nakładane na oryginalne strony Wiki, ponieważ podmiana synonimów mogłaby naruszać zatwierdzone sformułowania ekspertów. Włączenie tej opcji pozostaje decyzją polityczną konkretnej spółdzielni.

---

## 7. Rekomendacje wdrożeniowe dla organizacji (checklista operacyjna)

Przed uruchomieniem platformy w środowisku produkcyjnym zespół operacyjny i zarząd powinny zrealizować następującą listę kontrolną:

- [ ] **Twarde uwierzytelnianie i brak kont testowych:** Upewnić się, że `MFA_REQUIRED=true` (wymuszane w `compose.prod.yaml`), samorejestracja w Keycloak jest wyłączona, a pierwsze konto administratora utworzono skryptem `create-admin.sh` z jednorazowym hasłem i wymuszeniem TOTP.
- [ ] **Polityka dostawców AI i sufit operatora:** Jawnie skonfigurować `LLM_PRIVATE_DATA_ENDPOINTS`, `LLM_ALLOW_CLOUD` oraz `LLM_CLOUD_HOSTS` w `.env`. Przed włączeniem chmurowego LLM dla korpusu kanonicznego uzyskać uchwałę zarządu potwierdzającą zgodę autorów.
- [ ] **Sekrety kryptograficzne tarczy:** Wygenerować niezależne, losowe klucze `watermark_key` oraz `honeypot_key` i zamontować je wyłącznie przez Docker Secrets (`/run/secrets`). Bez tych kluczy znakowanie wodne i generowanie/śledzenie kanarków pozostają nieaktywne.
- [ ] **Zasilenie i rozmieszczenie kanarków:** Po załadowaniu początkowego korpusu i wykonaniu pierwszego klastrowania k-means wstrzyknąć zestaw kanarków poleceniem `spoldzielnia honeypot` (lub przez `POST /admin/honeypots` z MFA), aby zostały optymalnie umieszczone pomiędzy realnymi klastrami tematycznymi.
- [ ] **Aktywacja alertów bezpieczeństwa:** Skonfigurować wewnętrzny `alert_webhook_url` (np. przekaźnik do zespołu bezpieczeństwa / czatu operacyjnego), aby zdarzenia `HONEYPOT_TRIGGERED`, `COVERAGE_LOCK` i blokady `CRITICAL` trafiały do ludzi w czasie rzeczywistym.
- [ ] **Cykliczna weryfikacja audytu i zakotwiczenie skrótu:** Harmonogramowo uruchamiać `spoldzielnia audit-verify` i zapisywać parę `(head_id, head_hash)` w zewnętrznym, nieedytowalnym repozytorium (ochrona przed obcięciem ogona logów).
- [ ] **Przegląd kalibracji po 30 dniach:** Przeanalizować rozkład zdarzeń `SHIELD_DECISION` i `VERBATIM_BLOCKED` po pierwszym miesiącu pracy rzeczywistych członków i — jeśli zachodzi taka potrzeba — dostroić wagi detektora semantycznego oraz progi międzyjęzykowe.
- [ ] **Próba odtworzenia (DR):** Regularnie wykonywać `make dr-rehearsal` z weryfikacją sum kontrolnych, łańcucha audytu i separacji klucza KEK w osobnym pakiecie `age`.
