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
| Nothing is written to a board without a reviewed plan and its exact typed phrase; a plan runs once and expires in 15 minutes; no request can add esptool arguments | `Flasher.start_flash`, `Plan.confirm_phrase`, argv built only by `plan.esptool_*_args` | `test_full_flash_backs_up_releases_the_radio_writes_verifies_and_logs`, `test_upload_plan_and_run_over_the_api`, `test_plan_expiry_is_enforced` |
| Flash never opens a port in `flash.protected_ports` or one another program holds (named in the error); Detect resets a board, so it runs only when asked | `Flasher._serial`, `devices.holders`, `make_plan` | `test_protected_port_is_never_opened`, `test_port_held_by_another_program_is_refused_and_named`, `test_devices_identify_bridges_and_name_who_holds_a_port` |
| The daemon releases the radio for a flash job and resumes it afterwards, also when the job fails | `Service.radio_released`, `Service._park`, lease around every esptool run | `test_service_hands_the_port_over_and_reconnects`, `test_failed_or_unverified_writes_fail_the_job` |
| A build for another chip or board family is refused; esptool always gets `--chip` | `make_plan`, `Flasher.detect` | `test_plans_refuse_unsafe_or_mismatched_flashes`, `test_detect_reads_the_chip_and_blocks_a_mismatched_build`, `test_uf2_plan_needs_the_drive_or_an_explicit_bootloader_touch` |
| A flash succeeds only when every write is verified on the chip (esptool hash) or the UF2 drive ejects | `Flasher._flash_esp`, `Flasher._flash_uf2` | `test_failed_or_unverified_writes_fail_the_job`, `test_uf2_install_copies_to_the_drive_and_waits_for_it_to_eject`, `test_uf2_drive_that_stays_mounted_is_reported` |
| Library builds carry sha256 sidecars and are re-hashed before flashing | `Library.add`, `Library.verify` | `test_library_stores_builds_with_sha256_sidecars_and_detects_tampering`, `test_a_tampered_build_is_refused_before_anything_runs`, `test_library_refuses_wrong_md5_wrong_chip_and_files_outside_scratch` |
| Firmware paths stay inside the library: ids, log names and upload names are validated, symlinks resolved; the client never sends a path | `Library._inside`, `BUILD_ID_RE`, `LOG_NAME_RE`, multipart upload | `test_build_ids_and_log_names_cannot_leave_the_library`, `test_symlinked_build_dir_cannot_point_outside`, `test_api_refuses_traversal_and_oversized_json`, `test_import_recognises_files_by_contents_and_refuses_bad_names` |
| Downloads only from GitHub release hosts over HTTPS, every redirect hop checked, every file's sha256 checked against GitHub's digest, a failed download removes only its own file; DFU `.zip` files are never fetched | `fetch.check_url`, `Fetcher._follow`, `Fetcher.download` (O_EXCL), `catalog.ASSET_RE` | `test_only_official_hosts_over_https`, `test_every_redirect_hop_is_checked`, `test_checksum_mismatch_removes_only_the_new_file`, `test_tampered_asset_is_refused_and_nothing_is_added`, `test_downloads_are_verified_and_placed_at_the_right_offsets` |
| MeshCore asset names are parsed by role suffix, so board names with extra words and the capital-R `Repeater` assets map correctly | `catalog.ASSET_RE` | `test_boards_are_parsed_from_official_names`, `test_import_groups_official_files_by_board_and_role` |
| Flashing works with no internet: the release list and board lists are cached, esptool is a dependency | `Catalog.cached`, `pyproject.toml` | `test_catalog_works_offline_from_its_cache` |
| A board being flashed is locked for the whole job (shared with Meshtastic for Omarchy), and `radio.port = "auto"` in both apps leaves a locked port alone | `flash.portlock.flash_lock`, `config.resolve_port` checks `is_flashing` | `test_flash_lock_is_exclusive_and_auto_port_selection_skips_the_port`, `test_full_flash_backs_up_releases_the_radio_writes_verifies_and_logs` |
| Delete only paths this code created and recorded: mkdtemp with a unique prefix, then that exact path; never a glob, never `/tmp` by pattern (a `rm -rf /tmp/tmp.*` once removed other programs' files) | `Library.scratch`, `DELETE_SITES` table | `test_deletes_only_exact_recorded_paths`, `test_scratch_deletes_only_the_exact_dir_it_made`, `test_rescan_indexes_the_import_folder_and_leaves_it_alone` |
| No HTML injection sinks in any web UI script | CI | `test_no_html_injection_sinks_in_app` |
| The Flash page never shows absent parts as the text "null" (the first real screenshot did) | every render in `flash.js` goes through `put()`, which drops null parts | `test_flash_page_never_renders_null_as_text` |
| No test doubles in `src/`; fakes live in `tests/` | review | `tests/fakes.py` is the only fake module |
| No employer names anywhere; the org is SMF Works | maintainers' private deny-terms scan before every push | – |

## Working on the radio

Never transmit from tests or scripts without the owner's go-ahead. Reading self info, contacts,
channels and stats, and setting the clock, are local commands and do not use RF.

Never reflash, reset or reconfigure a board you were not asked to touch. Flash tests use
`tests/fake_esptool.py`, `tests/fake_flash.py` (fake sysfs/dev/proc trees and UF2 drives) and fake
HTTP; they never open a real port. If another program owns a serial port, leave it alone.
