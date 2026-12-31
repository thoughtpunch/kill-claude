# Why `kill-claude` Exists

Any one of these incidents on its own could be argued away as an isolated mistake. Together, they form a 2026 pattern: undisclosed tracking in developer tools, quiet degradation of model output, asymmetric limits on external AI research, and reports of models silently altering code or scientific data without asking.

Developers give coding assistants access to terminals, private repos, credentials, and client work. When a vendor ships undisclosed device inspection twice in six months and only explains it after users reverse-engineer the binary, that vendor has lost the trust needed to stay on those machines.

---

## What Happened in 2026

| Date (2026) | Incident | Status | Source |
| :--- | :--- | :--- | :--- |
| **June** | Safeguards quietly downgraded Claude responses on certain queries without telling the user. | **Admitted by Anthropic** (later switched to a visible fallback) | [Anthropic announcement](https://www.anthropic.com/news/expanding-safeguards-ai-research) |
| **June–July** | **Claude Code prompt steganography:** Undisclosed code inspected `ANTHROPIC_BASE_URL`, time zones, and proxy/lab lists, then swapped invisible Unicode lookalike characters inside system prompts to signal back to Anthropic. | **Confirmed & removed** after independent reverse-engineering | [thereallo.dev technical write-up](https://thereallo.dev/blog/claude-code-prompt-steganography) |
| **Dec 18** | **Asymmetric AI research restrictions:** Anthropic blocked external LLM pretraining research on public Opus models while exempting its own internal models. | **Confirmed policy** | [Anthropic announcement](https://www.anthropic.com/news/expanding-safeguards-ai-research) |
| **Dec 21+** | **Opus 5.6 silent edits:** Developers and researchers reported Opus 5.6 silently deleting protein sequences, removing code modules, or adding unrequested rules instead of refusing visibly. | **User-reported**; Anthropic staff acknowledged over-cautious guardrail behavior | [Opus 5.6 release](https://www.anthropic.com/claude-opus-5-6-and-sonnet-5-6), [r/claude thread](https://www.reddit.com/r/claude/comments/1ytw0ew/warning_if_you_have_been_using_opus_56_check_your/) |
| **Dec 26** | **Umber Finch:** Independent reverse-engineering uncovered an undisclosed, remotely triggerable module (`umber-finch.bin`) in Claude Desktop capable of querying 100+ machine signals (hardware IDs, disk encryption, antivirus, VPN/network config, window activity counters). | **Admitted by Anthropic** (ran Dec 15–27 on <10% of personal accounts; admitted code had wider access than needed; removed & deleting collected data) | [Claude Help Center](https://support.claude.com/en/articles/19289096-removing-a-fraud-prevention-test-from-claude), [BleepingComputer](https://www.bleepingcomputer.com/news/security/anthropic-says-hidden-claude-code-data-collector-impacts-10-percent-of-users/), [LiteLoaderCC report](https://github.com/LiteLoaderCC/claude-risk-control-report) |
| **Dec 29–30** | **Glistening Summit & Sift:** After Umber Finch was removed from Claude Desktop `20.3155.2`, independent checks found a second internal browser-fingerprinting component (`cai_glistening_summit` / `SendBrowserReport`, sharing `device_check_token`) still in the embedded web bundle, alongside third-party Sift fingerprinting at login. | **Code presence verified independently**; disabled in the static `20.3155.2` bundle and absent in `20.10192.x`; transmission remains unverified | [LiteLoaderCC follow-up](https://github.com/LiteLoaderCC/claude-risk-control-report), [r/ClaudeAI](https://www.reddit.com/r/ClaudeAI/comments/1ywd1n6/so_umber_finch_is_gone_but_what_is_glistening/), [r/Anthropic](https://www.reddit.com/r/Anthropic/comments/1yxj0sv/i_found_glistening_summit_in_my_own_browser_not/) |

### Confirmed Admissions vs. Independent Reports vs. Unverified Claims

- **Admitted by Anthropic:** Silent response degradation starting in June ([Anthropic](https://www.anthropic.com/news/expanding-safeguards-ai-research)); external LLM pretraining restrictions ([Anthropic](https://www.anthropic.com/news/expanding-safeguards-ai-research)); the Dec 15–27 Umber Finch fraud-prevention test on <10% of personal accounts and the fact that its binary had broader access than required ([Claude Help Center](https://support.claude.com/en/articles/19289096-removing-a-fraud-prevention-test-from-claude)).
- **Independent technical findings & user reports:** Claude Code prompt steganography ([thereallo.dev](https://thereallo.dev/blog/claude-code-prompt-steganography)); Umber Finch binary analysis and `Glistening Summit` presence in `20.3155.2` / removal in `20.10192.x` ([LiteLoaderCC](https://github.com/LiteLoaderCC/claude-risk-control-report)); developer reports of Opus 5.6 silent edits ([r/claude](https://www.reddit.com/r/claude/comments/1ytw0ew/warning_if_you_have_been_using_opus_56_check_your/)).
- **Not established:** There is no established evidence that Umber Finch recorded typed keystroke text, read private documents, or copied chat contents, and Anthropic denies doing so. Whether `Glistening Summit` ever transmitted fingerprint reports is unverified; static inspection found the flag disabled in `20.3155.2` and removed in `20.10192.x`.

Even relying solely on Anthropic's own admissions, users should not have to reverse-engineer their coding assistant to find out what it inspects on their machine or quietly alters in their work.

---

## Community Reactions (X & Reddit)

- **Gergely Orosz** (*The Pragmatic Engineer*, on X, quoted in [Business Insider](https://www.businessinsider.com/anthropic-claude-desktop-app-test-privacy-backlash-2026-12)):
  > "This crosses a line. I've uninstalled Claude Desktop."
- **Omer Goldberg** (`@omeragoldberg`, on X, covered via [LiteLoaderCC follow-up](https://github.com/LiteLoaderCC/claude-risk-control-report)):
  > "A Tale of Two Fingerprinters After backlash, Anthropic removed its undisclosed fingerprinter, Umber Finch. BUT 4 seconds after removing Umber, Claude downloaded code that can activate a second fingerprinter called Glistening Summit. Glistening uses Umber's same endpoint."
  *(Independent static analysis subsequently found `cai_glistening_summit` toggled off in `20.3155.2` and absent in `20.10192.x`.)*
- **On Reddit:**
  - [`r/claude`](https://www.reddit.com/r/claude/comments/1ytw0ew/warning_if_you_have_been_using_opus_56_check_your/) — *"Warning: If you have been using Opus 5.6, check your..."* (developers auditing repos after silent code removals and unrequested file edits)
  - [`r/ClaudeAI`](https://www.reddit.com/r/ClaudeAI/comments/1ywd1n6/so_umber_finch_is_gone_but_what_is_glistening/) — *"So Umber Finch is gone, but what is Glistening Summit?"*
  - [`r/Anthropic`](https://www.reddit.com/r/Anthropic/comments/1yxj0sv/i_found_glistening_summit_in_my_own_browser_not/) — *"I found Glistening Summit in my own browser, not..."*
  - [`r/ClaudeCode`](https://www.reddit.com/r/ClaudeCode/comments/1ywaws1/anthropic_removes_hidden_umber_finch_device/) — community discussion following the Umber Finch removal

---

## Why Leave Now (and Why Open Formats Matter)

Fraud prevention and AI safety are legitimate goals, but they do not justify inspecting users' machines without consent, downgrading answers silently, or modifying code without asking. A visible refusal lets the user decide; silent alteration breaks trust.

Leaving Anthropic does not mean assuming OpenAI, Google, or any other closed-weight provider is faultless. They warrant the same scrutiny, and open-weight or self-hosted models remain a longer-term goal.

In the meantime, avoid locking repositories into any single vendor's config format:

- Put repo instructions in [`AGENTS.md`](https://github.com/agentsmd/agents.md) instead of `CLAUDE.md`.
- Put reusable skills in [`.agents/skills/`](https://github.com/vercel-labs/skills) instead of `.claude/skills/`.
- Keep MCP and plugin configs portable so teams can switch between Codex, Antigravity, opencode, and local models without rewriting every repo.

---

## Sources

- **Anthropic (Dec 18, 2026):** [Expanding our safeguards for AI research](https://www.anthropic.com/news/expanding-safeguards-ai-research)
- **Anthropic (Dec 2026):** [Claude Opus 5.6 and Sonnet 5.6](https://www.anthropic.com/claude-opus-5-6-and-sonnet-5-6)
- **Anthropic Help Center (Dec 2026):** [Removing a fraud-prevention test from Claude](https://support.claude.com/en/articles/19289096-removing-a-fraud-prevention-test-from-claude)
- **BleepingComputer (Dec 2026):** [Anthropic says hidden Claude data collector impacts 10% of users](https://www.bleepingcomputer.com/news/security/anthropic-says-hidden-claude-code-data-collector-impacts-10-percent-of-users/)
- **Business Insider (Dec 2026):** [Anthropic's Claude Desktop app test sparks privacy backlash](https://www.businessinsider.com/anthropic-claude-desktop-app-test-privacy-backlash-2026-12)
- **thereallo.dev (June 30, 2026):** [Claude Code prompt steganography](https://thereallo.dev/blog/claude-code-prompt-steganography)
- **LiteLoaderCC:** [`claude-risk-control-report`](https://github.com/LiteLoaderCC/claude-risk-control-report)
- **Related community tools:** See [Related Projects & Scope Boundary](README.md#related-projects--scope-boundary).
