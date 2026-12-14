# Claude Agent Workflow

These rules apply to Claude-driven changes in this Streamlit search application. Treat a change as not ready to merge or promote until every applicable gate below has passed and its result is reported.

## Governance and execution limits

- Before editing, identify the requested behavior, the files in scope, and the checks that can validate it. Keep changes limited to that scope.
- For any failing command or validation step, allow at most three total attempts: the initial attempt and two retries. A retry must be based on new evidence or a specific corrective change; do not repeat an unchanged action.
- Report errors with the failed command or step, the relevant error, and the attempted correction. Do not suppress failures, claim success after a partial run, or replace a failing check with an unrelated one.
- Stop and report a blocker when three attempts fail, required tooling or credentials are unavailable, external services are inaccessible, or a safe test would require an unapproved destructive or production action. Do not loop, broaden scope, or bypass a gate to get a green result.
- Validate in checkpoints: inspect before editing; run focused checks after each logical change; run the full applicable quality gates before declaring completion. Re-check affected behavior after any fix to a failed gate.
- Do not merge or promote code unless all mandatory gates pass. If a gate is genuinely not applicable, state why and provide evidence; a missing test or unavailable tool is not a pass.

## Secure development (OWASP)

- Use the OWASP Top 10 and relevant OWASP ASVS controls as the secure-coding baseline. Review changed code for injection, broken access control, insecure design, security misconfiguration, vulnerable dependencies, authentication/session weaknesses, and unsafe logging.
- Validate and normalize untrusted input at the application boundary with explicit type, length, format, and allowlist checks appropriate to its use. Reject invalid input clearly. Encode untrusted data for its output context; do not build executable HTML or JavaScript from untrusted values.
- Keep outbound destinations and redirects allowlisted; do not trust user-supplied URLs, paths, or identifiers. Preserve or strengthen existing URL validation.
- Never add credentials, tokens, personal data, or sensitive scraped data to source, logs, tests, or prompts sent to external services. Use synthetic fixtures for tests and redact diagnostic output.
- For every code change, run the available dependency vulnerability scan against the project dependencies (for example, `pip-audit -r requirements.txt` when installed), plus available secret and static-security checks. Resolve all new critical/high findings before promotion; document pre-existing findings separately. Do not silently skip a scan because a tool is missing.
- Add focused security tests for changed trust boundaries, including malformed, oversized, unexpected, and hostile inputs as relevant. Verify that errors fail safely and do not disclose secrets or stack traces to users.

## Mandatory quality gates

Run the relevant existing tests and add focused tests where a required behavior is not covered. The current standalone scripts are not automatically proof of a complete test suite: identify whether a command is interactive or reaches a live site before using it as a gate. Prefer deterministic, isolated tests with synthetic data.

| Gate | Required evidence | Pass criteria |
| --- | --- | --- |
| Unit | Tests for changed functions and edge cases | All selected tests pass; no skips that hide a failure |
| Integration | Tests of affected module/data/UI boundaries | All selected tests pass using controlled fixtures; no unexpected network dependency |
| Functional | Tests of requested user-visible behavior | Every changed acceptance scenario passes |
| Regression | Existing relevant tests plus a check for preserved behavior | All relevant tests pass; no known regression introduced |
| Accessibility | Automated accessibility checks and keyboard/semantic review of changed UI | No critical or serious automated violations; changed interactions are keyboard operable and have accessible names, labels, and focus states; meet WCAG 2.2 AA for changed flows |
| End-to-end | Browser test of the affected user journey in a controlled environment | All required journey assertions pass; no console errors or failed required requests |

- A gate passes only when its required checks have actually run and produced zero failures. Report exact commands and outcomes. Do not describe a category as passed based only on syntax checks, manual inspection, or unrelated tests.
- Do not use a production or preproduction site as a test target unless the user explicitly authorizes it. If the project has no controlled E2E target or lacks a category's harness, report that gate as blocked and do not call the change merge-ready.

## Lighthouse MCP quality gate

- Use the configured Lighthouse MCP integration to test the deployed preview or local app after the E2E flow is available. Run both mobile and desktop audits for the affected entry page and any materially changed journey pages.
- Require, for both device profiles, Lighthouse scores of at least **90 Performance**, **95 Accessibility**, **95 Best Practices**, and **95 SEO**. Also require no failing Core Web Vitals assessment when field data is available. A missing field-data assessment must be reported as unavailable, not represented as a pass.
- Treat any score below threshold, failed audit, or inability to run Lighthouse MCP as a blocking gate. Fix the issue and rerun the affected audits within the retry limits above; do not waive thresholds or fabricate results.
- Include the audited URL/environment, device profile, four category scores, Core Web Vitals status, and any blocking findings in the validation summary. Do not send secrets or private user data to the MCP service.
