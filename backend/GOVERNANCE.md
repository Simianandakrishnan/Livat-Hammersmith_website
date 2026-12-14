# Governance, Security & Quality Gates Policy

This document defines the execution guardrails, OWASP security controls, mandatory test gates, and Lighthouse auditing requirements for the **Livat Hammersmith Search** application and Antigravity agent workflows.

---

## 1. Antigravity Execution Governance & Guardrails

Implemented in [`governance.py`](governance.py) and enforced in [`app.py`](app.py):

- **Bounded Retries (`RetryBudget`)**:
  - Maximum `max_attempts = 3`, exponential backoff capped at `0.5s`, and hard wall-clock ceiling `max_elapsed_s = 2.0s`.
  - Prevents infinite retry loops against transient file I/O (`_read_search_csv`) or Redis socket errors (`connect_timeout <= 0.15s` on localhost with `30s` cooldown).
- **Loop & Timeout Stop Conditions (`ExecutionGuard`)**:
  - Enforces deterministic `max_steps` and `timeout_s` checkpoints; raises `ExecutionLimitError` cleanly when exceeded.
- **Validation Checkpoints**:
  - Pre-promotion CSV schema & row-count validation (`config.MIN_ROWS`, `config.MIN_ROW_RATIO`, `config.MIN_CONTENT_RATIO`) in `refresh_pipeline.py` keeps the previous dataset live if a crawl or refresh fails.
- **Error Handling**:
  - Zero bare `except: pass` blocks in `app.py`, `governance.py`, or `redis_cache.py`; recoverable fallbacks log structured warnings/debug traces via Python `logging`.

---

## 2. OWASP Security Controls

- **Input Validation & Sanitization**:
  - Every query parameter (`q`, `ai`, `business`, `cat`, `info`, `shop`, `sq`, `r`, `t`, `go`) and form field passes through `governance.sanitize_query_param()` / `governance.sanitize_slug_param()` (enforcing length limits, stripping ASCII control characters and Unicode BiDi overrides, and strict `[a-z0-9_-]` route slugs).
- **XSS & Output Encoding**:
  - All dynamic HTML renders escape user input and scraped metadata via `html.escape(..., quote=True)`.
- **Open Redirect Prevention (`?go=`)**:
  - `governance.validate_redirect_url()` restricts redirects strictly to `http`/`https`, blocks `javascript:`/`data:`/userinfo `@` spoofing/protocol-relative `//` URLs, and verifies an exact host match against `SITE_URL`.
- **Static & Dependency Security Scans**:
  - **SAST**: `python -m bandit -q app.py governance.py redis_cache.py` must pass with **0 High / 0 Medium / 0 Low** issues.
  - **SCA**: `python -m pip_audit -r requirements.txt` must pass with **0 known vulnerabilities**.

---

## 3. Mandatory Quality Gates (Pre-Promotion)

Before promoting code changes, all tiers below must pass with zero unresolved failures:

| Gate | Tool / Suite | Pass Criteria |
| --- | --- | --- |
| **Unit & Security/Governance** | `pytest tests/test_security_and_governance.py tests/test_redis_cache.py tests/test_cache_manager.py tests/test_validation.py` | 100% pass; query latency `< 100ms` cached |
| **SAST Security** | `bandit` | 0 High / 0 Medium issues |
| **Dependency Vulnerabilities** | `pip-audit -r requirements.txt` | 0 known CVEs |
| **Functional, Accessibility & E2E** | Playwright E2E + Axe/ARIA checks (`verify_voice_advanced.py`) | 0 console/page errors, all voice/UI/carousel flows green |
| **Lighthouse Audit Gate** | Lighthouse (`lighthouserc.json` + `.github/workflows/quality-gates.yml`) | Performance >= 0.70, Accessibility >= 0.85, Best Practices >= 0.85, SEO >= 0.80 |
