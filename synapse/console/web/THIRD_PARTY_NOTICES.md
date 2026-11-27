# Third-party notices

Files shipped in the console and customer builds that are not ours.

## IBM Plex Sans and IBM Plex Mono

- Copyright © 2017 IBM Corp. with Reserved Font Name "Plex"
- Licence: SIL Open Font License 1.1, full text in `fonts/IBM-Plex/LICENSE.txt` (copied unchanged from the npm packages; both carry the same text)
- Source: https://github.com/IBM/plex, npm `@ibm/plex-sans@1.1.0` (published 2024-11-11) and `@ibm/plex-mono@2.5.0` (published 2026-06-11), files from `fonts/complete/woff2/`
- The font bytes are unmodified (the sha256 below holds in the source tree and in both builds). The source files keep their original names; Vite adds a content hash to the file name in `dist/assets`, the bytes stay the same. Do not subset or re-encode them: a modified version may not use the name "Plex"

| File | Package | sha256 |
|---|---|---|
| `IBMPlexMono-Medium.woff2` | @ibm/plex-mono 2.5.0 | `33faf307fa6031fb4062276d7320a6d632de890cbb347576fd80cfa01077bc25` |
| `IBMPlexMono-Regular.woff2` | @ibm/plex-mono 2.5.0 | `ba204497f16b6d334cee9d1e963a831b73e3a56e1d6300a8489d18df7214b350` |
| `IBMPlexMono-SemiBold.woff2` | @ibm/plex-mono 2.5.0 | `6a825b4824c01cbb401e829e5a066a1818411bcb3538b5a5792c5ca9b82343c3` |
| `IBMPlexSans-Medium.woff2` | @ibm/plex-sans 1.1.0 | `5660f8a658f8bb50dbc005232f885eadffd2bc1c235c4f6fbb63469d1f9cde6d` |
| `IBMPlexSans-Regular.woff2` | @ibm/plex-sans 1.1.0 | `ba711a3085ff9f27440b6b9c4550cfc47c97bf36591d5da958b975bb3add8c1a` |
| `IBMPlexSans-SemiBold.woff2` | @ibm/plex-sans 1.1.0 | `f78048030eab62e860efa39a0df79e2e5581bf122eb95b9bc42c0b8a4988d205` |

## JavaScript packages in the console build

The console and customer builds each write `THIRD_PARTY_LICENSES.txt` (vite plugin `thirdPartyLicences.ts`): every package the build bundles, plus its lockfile dependencies (some packages inline theirs), with version, licence name and the licence text from the package. `scripts/check-dist.mjs` and `scripts/check-dist-customer.mjs` fail a build without it.

- Base UI (`@base-ui/react` 1.9.0, published 2026-10-09, MIT, ADR 0084) and its dependencies `@base-ui/utils` 0.5.0, `@floating-ui/core` 1.8.0, `@floating-ui/dom` 1.8.0, `@floating-ui/react-dom` 2.1.9, `@floating-ui/utils` 0.2.12 and `reselect` 5.3.0, all MIT.

