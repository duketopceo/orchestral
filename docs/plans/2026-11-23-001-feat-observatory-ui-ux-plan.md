---
artifact_contract: ce-unified-plan/v1
artifact_readiness: implementation-ready
product_contract_source: ce-plan-bootstrap
---

# Plan: Orchestral observatory UI/UX

**Date:** 2026-11-23
**Route:** software implementation plan
**Depth:** Standard
**Status:** ready for review

## Feature description

Plan UI/UX work for the Orchestral observatory surfaces (the Score page and
story cards in `ui/`), aligned with the repo's existing design system and the
roadmap's "Next" priorities (reproducible comparisons, model studies, publish
evidence).

## Problem frame

The observatory is the user-facing product surface. It has a shipped design
system (`ui/tokens.css`, `ui/app.css`, `ui/theme.js`, brand lockups) and
including details like the "The Score, KTD2" token contract noted in
`orchestral/design_tokens.py`, but the UI/UX surface has not been planned as
a work stream: there is no card/composition/typography/motion/accessibility
audit, no copy refresh tied to roadmap items, and no prioritized plan for the
"Observatory SPA" improvements the roadmap calls its current shipped item.

Scope boundary: this plan is UI/UX only — no model-study, observatory
publication, or sync changes. Publication (observatory as the public face)
rides later with a separate plan.

## Existing design context (ce-frontend-design, existing-system mode)

Detected signals: `ui/tokens.css` (custom properties, `--canvas`/`--surface`/
`--rule`/`--ink`/`--ink-2`/`--ink-3`), `ui/app.css` (1176 lines), `ui/theme.js`,
`ui/app.html`, `ui/brand/*.svg`, fonts Instrument Sans + IBM Plex Mono in
`ui/fonts/`. This is an **existing design system** — structural guidance
applies, style opinions yield to the system.

- **Visual thesis (existing):** editorial instrument, strong typography, dense
  but readable, thin borders, per-theme ink-on-paper hierarchy.
- **Content plan (planned):** Score page = summary cards + per-run story
  cards; tune up the composition hierarchy.
- **Interaction plan (planned):** stagger card entrance on load, hover lift
  using existing border-radius scale, focus-visible states already required.

## Implementation units

### U1. Baseline audit (no code)

- Audit `ui/app.css` composition: first-viewport hierarchy, card usage,
  spacing scale consistency, typography scale.
- Copy scan: anything that sounds like marketing/prompt language vs. product
  utility, and vs. roadmap framing (comparisons, studies).
- A11y scan: focus states, contrast on cards, semantic HTML review of the SPA
  entry (`ui/app.html`).
- Access via `graphify query`/`grep` in `ui/` — read raw files only for lines
  already located.

### U2. Score-page composition

- Decide the summary-card pattern (cards as interaction containers or
  cardless layout) per composition rules.
- Touch `ui/app.css`; any new radius/spacing comes from `ui/tokens.css`.

### U3. Story-card pass

- One job per card: comparisons (`ui/js/views/compare.js`), provider,
  uncertainty — align with the honest-outcomes work (#183).
- Add provider attribution display where data exists (`ui/js/views/cards.js`).

### U4. Motion + polish

- Staggered entrance on SPA load (CSS baseline, `ui/app.js` via
  `ui/js/views/*`), hover lift via existing transitions in `ui/app.css`.

### U5. Docs touch-up

- Update `ui/app.html` meta/title if composition changes; verify with
  `scripts/` if a screenshot pipeline exists.

## Test scenarios

- U1: audit document captures concrete findings with file:line refs; no new
  design system introduced.
- U2/U3/U4: one screenshot pass; litmus checks pass — first screen has one
  strong anchor, each section has one job, no competing accents, motion
  improves hierarchy or is removed, no prompt language leaks in.

## Dependencies and sequencing

- Read-only audit (U1) → decide → implement U2–U4 → verify (one screenshot
  pass, fix glaring issues, move on).
- No new dependencies. Stack stays `ui/` only (plain CSS/JS).

## Risks and non-goals

- Risk: aesthetic taste vs. roadmap data — mitigated by grounding decisions
  in existing tokens.
- Non-goal: observatory publication, sync changes, or user-facing product
  study tooling.

## Origin

`ROADMAP.md` (repo root) — observatory is the shipped flagship surface;
"Next" items are the value anchors this UI/UX work should serve.
