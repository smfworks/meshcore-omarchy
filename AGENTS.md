# AGENTS.md

Rules for anyone (human or agent) changing this repo. When a mistake shows up twice, or once as a
High/Medium review finding, fix it at the highest level that works: architecture, then types, then
a lint/CI check whose message names the fix, then a behaviour test that fails on the real mistake.
Docs come last. Add a row below in the same change.

## Rule table

| Rule | Enforced by | Proven by |
| --- | --- | --- |
| mcxd stays up with no USB companion; the UI never shows a raw "failed to fetch" | `Service.run` retries with backoff and wakes on new serial devices; DTR-safe probe (no `create_serial` invert); `describeRequestError` in the web UI | `test_service_stays_up_when_radio_is_missing`, `test_ai_draft_works_when_radio_is_offline`, `test_failed_to_fetch_is_named_as_daemon_down` |
| The bot never transmits on the Public channel (by name or well-known key) | config validation, `Bot.decide`, re-check before send, `Service.send_text(source="bot")` | `tests/test_bot.py::test_never_answers_public_channel_even_if_allowlisted`, `tests/test_service.py::test_bot_can_never_send_on_public_channel`, `tests/test_config.py::test_public_channel_cannot_be_allowlisted` (each fails if its check is removed) |
| The bot answers only allowlisted contacts/channels; off by default | `BotConfig.enabled = False`, `Bot.decide` | `tests/test_bot.py`, `tests/test_config.py::test_defaults_are_safe` |
| Bot replies carry `[ai]`; tagged messages are never answered | `clean_model_output(tag=...)`, `Service.send_text` refuses untagged bot text, `Bot.decide` | `test_answers_allowlisted_dm_with_tag`, `test_never_answers_ai_tagged_messages`, `test_bot_messages_must_carry_tag` |
| Bot airtime ≤ 1% of the last hour, counting all TX | `AirtimeGovernor`, firmware `tx_air_secs` reconcile, `airtime_fraction` capped at 0.01 | `tests/test_airtime.py`, `test_airtime_budget_blocks_replies` |
| Mesh text is untrusted: fenced in prompts, rendered as text | `ai/sanitize.fence`, DOM `textContent` only, QML `Text.PlainText` | `test_prompt_fences_untrusted_text`, `test_no_html_injection_sinks_in_app`, `test_plugin_runs_mcx_by_absolute_path_and_plain_text` |
| AI calls only to 127.0.0.1 over HTTP; refused at ≥85 °C GPU or <12.4 GB free memory | `Config.validate`, `ai/resources.refusal` | `test_model_endpoint_must_be_local_http`, `tests/test_resources.py`, `tests/test_llm.py` |
| Web API on loopback only, token + Host/Origin checks; no token in URLs | `Config.validate`, `WebApp.guard`, one-time login codes | `tests/test_web.py` |
| Transmitting adverts or Public-channel posts needs explicit confirmation | `/api/advert` `confirm`, `/api/send` `confirm_public`, CLI `--yes`/`--confirm-public` | `test_advert_needs_confirmation`, `test_public_channel_send_needs_confirmation` |
| Map download never takes free space under the floor (50 GB default) | estimate + floor check per chunk, watcher kills extract | `test_download_stops_before_crossing_disk_floor` |
| No private IPs, `/home/<user>` paths or node keys in the repo | CI | `tests/test_repo_hygiene.py` |
| Vendored JS/CSS is unmodified and licensed | pinned SHA-256 | `tests/test_webui.py::test_vendored_files_unchanged_and_licensed` |
| Every file `index.html`/`app.js` references exists (a missing `index.html` once shipped locally) | CI | `test_index_references_existing_files`, `test_app_imports_exist` |
| No test doubles in `src/`; fakes live in `tests/` | review | `tests/fakes.py` is the only fake module |
| No employer names anywhere; the org is SMF Works | maintainers' private deny-terms scan before every push | – |

## Working on the radio

Never transmit from tests or scripts without the owner's go-ahead. Reading self info, contacts,
channels and stats, and setting the clock, are local commands and do not use RF.
