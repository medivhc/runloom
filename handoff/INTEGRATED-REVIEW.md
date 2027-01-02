# Handoff integration review (2026-12-29)

> 历史交接证据，记录原候选当时状况；不替代当前主线的真实验收。最新产品愿景见 [VISION](../VISION.md)，研发状态及新增验证见 [PRODUCT-LOG](../PRODUCT-LOG.md) 和 [REVIEW-SCORECARD](../REVIEW-SCORECARD.md)。

This candidate starts from handoff draft #10 at 066876ab6d48d1a6310debe844c463b8f668db05. It is not a deployment or an approval of the original candidate. The independent branches below remain intact.

| Independent draft | Exact head | Independently verified result |
| --- | --- | --- |
| #11 bounded gate logs | e92fc5d5b76889d33afd731da96d30380a9ab95a | CI 52416851742: 298 tests, actual pinned Docker exact-limit/overflow/continuous stderr and Web checks; artifact 18100786656; owned gate containers removed. |
| #12 TRIAGE | 6ba185be1b09091bf06540b143f56b2ce90e6d44 | CI 52419478306: 329 tests, malformed duplicate counts and explicit Markdown disposition checks, rejected API results preserve lease and private local evidence. |
| #13 Issue and replan | b9db238a6661a9957308296f3dc94f68cb1ebe2d | CI 52419812081: Ruff and 302 tests, including actual localhost HTTP. Upstream offset pagination still isn't transactional. |
| #14 mobile quota warning | c6d061ac7e8c3b4a3c3a760b54d5342ff49b1693 | CI 52420074041: 276 tests and Chromium touch-view emulation at 390/320 px, permission and queue reorder. Physical phone and reader are not verified. |

| #16 dashboard history projection | a4ec3714c3bb74fbe6b8eaf4a8736db44fc8c1ec | CI 52421272907: 285 tests, legacy 944413 vs projected 15224 response bytes, actual Chromium 10/1000 archived rows, global count, old dependency, stale response race and legacy dashboard regression. |

The local integration applied the exact five branch changes without a source conflict. It replaced branch-specific temporary verification workflows with one combined real-gates workflow and the normal read-only Ruff/Python check, to avoid duplicated work. It also corrected only the formatting of the gate-log fixture for Ruff. The earlier four-draft combined suite passed 380 tests and actual Docker/Chromium gates. The updated candidate adds the independently verified history projection; the combined hosted CI and browser history regression must independently pass.

Still open: authoritative server-side model routing policy (not proof of an actual provider invocation), safe release claim/drain interlock, actual L archive approval, independent evidence gaps, real model/production pilot approvals. No private evidence has been copied into this review. No original Codex restart, new real-model call, merge to main, or rollout is implied.

## Consolidated source-only candidate

The completed review chain is #10 → #15 → #17 → #18. The final reviewed source head is `cbee0e66f310e99d4e17f17558f0f9fc56dc4870`. The exact head passed Ruff and 409 tests (run 52426501707) and the complete real isolated Docker/Chromium integration (run 52426501635; artifacts 18105136847 and 18104748945). This includes the server-authorized routing policy, release admission/claim interlock, exact image rollback, actual Dockerfile API smoke, and history/dashboard regressions. The dedicated stacked-review workflows are replaced by one read-only isolated integration workflow, with no deployment or credentials, on main-targeted PRs and main pushes. The final main-targeted candidate must pass both checks anew using its actual checkout. Prior receipts are retained as history, not substituted for fresh checks.

Evidence boundary: the rollback rehearsal uses two distinguishable images of the same candidate source, not a production Compose environment or legacy-to-new upgrade. The new authority labels do not prove actual provider invocation. Real model experiments, L archive/self evidence, Web/pilot acceptance, and the initial gate-aware live upgrade remain separate. Source merge is authorized; no deployment, release activation, production data changes, or model calls are authorized by this merge.
