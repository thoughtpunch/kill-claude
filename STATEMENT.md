# Why We Built `kill-claude`

> **Short version:** This is not a reaction to a single bug or headline. It is a response to a recurring 2026 pattern of undisclosed client-side instrumentation, silent model degradation, asymmetric restrictions on independent research, and unauthorized silent edits to user work. Trust is a prerequisite of delegation — and developer tools should never require vendor lock-in.

---

## 1. The Pattern Across 2026

Individually, any single engineering misstep might be debated as an isolated mistake. Taken together, the events of 2026 reveal an institutional pattern in how Anthropic treats user consent, transparency, and developer autonomy:

| Date (2026) | Event | Status | Primary Source |
| :--- | :--- | :--- | :--- |
| **June** | Safeguards silently degraded Claude responses on certain queries without informing the user. | **Admitted by Anthropic** (later switched to visible fallback) | [Anthropic announcement](https://www.anthropic.com/news/expanding-safeguards-ai-research) |
| **June–July** | **Claude Code prompt steganography:** Undisclosed client-side logic inspected `ANTHROPIC_BASE_URL`, time zones, and proxy/lab indicators and covertly encoded signals into system prompts via Unicode lookalike substitutions. | **Confirmed & removed** after public reverse-engineering | [thereallo.dev technical write-up](https://thereallo.dev/blog/claude-code-prompt-steganography) |
| **Dec 18** | **Asymmetric AI research restrictions:** Anthropic announced restrictions blocking external LLM pretraining research on public Opus models while exempting internal research models. | **Confirmed policy** | [Anthropic announcement](https://www.anthropic.com/news/expanding-safeguards-ai-research) |
| **Dec 21+** | **Opus 5.6 silent modifications:** Researchers and developers documented cases of Opus 5.6 silently stripping scientific data (e.g., protein sequences) or inserting unrequested restrictions/changes without transparent refusal. | **Documented by users & acknowledged** by Anthropic researchers as over-cautious guardrail behavior | [Opus 5.6 release](https://www.anthropic.com/claude-opus-5-6-and-sonnet-5-6) |
| **Dec 26** | **Umber Finch:** Independent reverse-engineering exposed an undisclosed, remotely triggerable device-inspection module (`umber-finch.bin`) in Claude Desktop capable of querying 100+ system attributes (hardware IDs, security/antivirus/encryption state, VPN/network config, window activity counters). | **Confirmed by Anthropic** (ran Dec 15–27 on <10% of personal accounts; admitted code exceeded experiment scope; removed & deleting data) | [Claude Help Center](https://support.claude.com/en/articles/19289096-removing-a-fraud-prevention-test-from-claude), [BleepingComputer](https://www.bleepingcomputer.com/news/security/anthropic-says-hidden-claude-code-data-collector-impacts-10-percent-of-users/), [LiteLoaderCC report](https://github.com/LiteLoaderCC/claude-risk-control-report) |
| **Dec 29–30** | **Glistening Summit & Sift:** After Umber Finch was stripped from Claude Desktop `20.3155.2`, researchers found a second internal browser-fingerprinting component (`cai_glistening_summit` / `SendBrowserReport`, sharing the `device_check_token` endpoint) still present in the embedded web bundle, alongside third-party Sift device fingerprinting on login. | **Code presence verified**; disabled in static bundle and absent in newer `20.10192.x` builds; whether it transmitted reports remains unverified | [LiteLoaderCC follow-up verification](https://github.com/LiteLoaderCC/claude-risk-control-report) |

### Keeping Facts Distinct from Speculation

Credibility requires precision about what is established and what is not:

- **What is confirmed:** Anthropic shipped undisclosed client-side tracking in Claude Code (prompt steganography) and undisclosed device-inspection code in Claude Desktop (Umber Finch) twice within six months; admitted its Umber Finch module had broader collection capabilities than the experiment required; admitted silently weakening model outputs starting in June before moving to visible fallbacks; and enacted asymmetric restrictions limiting external AI research while exempting internal models.
- **What is *not* established:** There is no established evidence that Umber Finch logged keystroke contents, exfiltrated private files, or read user conversations, and Anthropic denies doing so. Independent static analysis found `Glistening Summit` toggled off in the `20.3155.2` bundle and absent in `20.10192.x`, and whether it ever transmitted reports is unverified. Broader allegations raised in state litigation (such as former safety staff declarations) remain disputed and untested in court.

Even sticking strictly to what is confirmed and admitted, the governance failure is clear: **users should not have to repeatedly reverse-engineer an AI assistant with shell, filesystem, and repository access just to discover what it is inspecting or silently altering.**

---

## 2. Why This Matters Ethically

AI coding assistants are not passive text editors. We grant them access to terminals, source code, private repositories, credentials, and client work — and increasingly delegate real engineering judgment to them. When a developer or organization adopts an AI vendor, it extends its **trust boundary** to that vendor.

The underlying concern is less about any single fraud-prevention experiment and more about the institutional habits they expose:

1. **Trust is a prerequisite of delegation.** Confidentiality and reciprocity cannot be maintained with software whose maker ships undisclosed device inspection twice in six months and only discloses it after independent reverse-engineering.
2. **Transparent refusal vs. silent alteration.** A clear refusal respects the user's agency and sets an honest boundary. Silently degrading answers, silently dropping scientific data, or modifying code without consent undermines agency and corrupts technical work.
3. **Ethical exceptionalism & ends-justify-the-means reasoning.** Fraud prevention, anti-distillation, and AI safety can all be legitimate goals. None of them justify bypassing informed consent, data minimization, proportionality, or honest disclosure. Safety without transparency and external accountability becomes its own risk.
4. **Concentration of moral authority.** A private commercial lab policing what legitimate science, open-source tooling, or independent AI research its users may conduct — while keeping its own internal models unrestricted — creates an unacceptable conflict of interest.

A technology that claims to serve humanity must respect human autonomy, privacy, and informed consent in its *means*, not only its stated *ends*.

---

## 3. Vendor Independence — Not Tribalism

Leaving Claude does not mean pretending other frontier cloud providers are ethically faultless. OpenAI, Google, and every major closed-weight provider warrant the same scrutiny around privacy, governance, and user agency. Many teams will ultimately want open-weight or self-hosted models as local and self-hosted capabilities mature.

The practical lesson is **never lock your engineering workflows into a single proprietary agent format**:

- Standardize repo instructions on open [`AGENTS.md`](https://github.com/agentsmd/agents.md) instead of vendor-locked `CLAUDE.md`.
- Store reusable skills in open [`.agents/skills/`](https://github.com/vercel-labs/skills) instead of `.claude/skills/`.
- Keep MCP and plugin configs portable across harnesses (`AGENTS.md`, `.agents/`, `.codex/`, Antigravity, Codex, opencode, and local/open-weight runners).

That way, whenever any vendor breaks trust — today or in the future — walking away is a clean engineering decision rather than a painful migration project.

---

## 4. Sources & Community Context

- **Anthropic (Dec 18, 2026):** [Expanding our safeguards for AI research](https://www.anthropic.com/news/expanding-safeguards-ai-research) (silent degradation admission & pretraining research restrictions)
- **Anthropic (Dec 2026):** [Claude Opus 5.6 and Sonnet 5.6](https://www.anthropic.com/claude-opus-5-6-and-sonnet-5-6)
- **Anthropic Help Center (Dec 2026):** [Removing a fraud-prevention test from Claude](https://support.claude.com/en/articles/19289096-removing-a-fraud-prevention-test-from-claude)
- **BleepingComputer (Dec 2026):** [Anthropic says hidden Claude data collector impacts 10% of users](https://www.bleepingcomputer.com/news/security/anthropic-says-hidden-claude-code-data-collector-impacts-10-percent-of-users/)
- **thereallo.dev (June 30, 2026):** [Claude Code prompt steganography technical analysis](https://thereallo.dev/blog/claude-code-prompt-steganography)
- **LiteLoaderCC:** [`claude-risk-control-report`](https://github.com/LiteLoaderCC/claude-risk-control-report) (Umber Finch technical teardown & Glistening Summit build verification)
- **Related `#DeClaude` projects:** See [Related Projects & Scope Boundary](README.md#related-projects--scope-boundary) in `README.md`.
