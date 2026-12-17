# Retired sdm options files

These sdm options files are no longer used by the app. They are kept here,
not deleted, so that past LotuS3 runs that used them can still be understood
and reproduced. The app doesn't read this folder.

Since 2026-12-09 the app uses one sdm options file per region, whatever the
sequencing platform: `sdm_Illumina_ITS_Spun.txt` for ITS1/ITS2,
`sdm_Illumina_SSU_Spun.txt` for SSU, and the PacBio files for full-length ITS.
The admin "Sdmopt" dropdown on the project page was removed at the same time.
The current files are documented on the `/lotus3_parameters` admin page
(`metadataconfig/lotus3_parameters.json`).

The usage figures below come from the LotuS3 commands the app recorded up to
2026-11-24. The app keeps only the latest command of each analysis, so earlier
runs that were later redone with another file aren't counted.

To reuse one of these files for a one-off manual run, pass its path to LotuS3
with `-sdmopt /lotus2_files/old_sdm_files/<file>`. To bring one back into the
app, move it back to `lotus2_files/` and restore the code and documentation
removed by the commit that moved it here.

---

## sdm_miSeq_ITS.txt

- **Region:** ITS1 / ITS2
- **Added:** 2024-09-25, based on LotuS3's own `configs/sdm_miSeq_ITS.txt`
- **Was used:** automatically for all ITS1/ITS2 runs (ITS and Eukaryome
  variants) until NextSeq uploads got their own file, then for every platform
  except NextSeq. Could also be chosen from the admin dropdown.
- **Retired:** 2026-12-09, replaced by `sdm_Illumina_ITS_Spun.txt` for all
  platforms. LotuS3 has no platform-specific settings for AVITI or NovaSeq:
  its own `sdm_AVITI.txt` is identical to its generic `sdm_miSeq.txt`.
- **Differs from `sdm_Illumina_ITS_Spun.txt`:**
  - `maxAccumulatedError` 0.75 (vs 2)
  - `maxPrimerErrs` 0 (vs 1)
  - `*RejectSeqWithoutRevPrim` / `*RejectSeqWithoutFwdPrim` not set (vs F):
    the mid-quality pass doesn't explicitly keep reads missing a primer
  - `trimHomonucleotide` not set (vs 12)
- **Used for:** 273 analyses in 142 projects (128 ITS2, 128 ITS2_eukaryome,
  9 ITS1_eukaryome, 8 ITS1), run between 2024-11-14 and 2026-11-24.

## sdm_miSeq2_SSU_Spun.txt

- **Region:** SSU
- **Added:** 2025-01-22 ("Use custom sdm file for SSU, and fix mass lotus2
  runs")
- **Was used:** automatically for all SSU runs until NextSeq uploads got
  their own file, then for every platform except NextSeq. Could also be chosen
  from the admin dropdown.
- **Retired:** 2026-12-09, replaced by `sdm_Illumina_SSU_Spun.txt` for all
  platforms.
- **Differs from `sdm_Illumina_SSU_Spun.txt`:**
  - `maxAccumulatedError` 3.75 (vs 2)
  - `maxPrimerErrs` 0 (vs 2)
  - `RejectSeqWithoutRevPrim` F (vs T): the reverse primer isn't required,
    even for high-quality reads
  - `*RejectSeqWithoutRevPrim` / `*RejectSeqWithoutFwdPrim` not set (vs F)
  - `trimHomonucleotide` not set (vs 12)
- **Used for:** 363 analyses in 125 projects (124 SSU_dada2,
  120 SSU_eukaryome, 119 SSU_vsearch), run between 2025-01-29 and 2026-10-08.
- **Note:** its truncation line was misspelled as `TruncateSequenceLengt:`
  until 2026-12-09. This had no effect: the value was -1 (no truncation),
  which is also sdm's default.

## sdm_miSeq_ITS_200.txt

- **Region:** ITS1 / ITS2
- **Added:** 2024-12-18 (renamed from `sdm_miSeq_200.txt`)
- **Was used:** only when an admin chose it from the dropdown.
- **Retired:** 2026-12-09, after being marked for deletion in
  `lotus3_parameters.json` on 2026-12-08 (commit `8599bc7`).
- **Differs from `sdm_miSeq_ITS.txt`:**
  - `minSeqLength` / `*minSeqLength` 80 (vs 110)
  - `TruncateSequenceLength` 200 (vs -1, no truncation)
  - `RejectSeqWithoutFwdPrim` F and `RejectSeqWithoutRevPrim` F (vs T):
    reads are kept even when the primers can't be found
  - `CheckForMixedPairs` F and `CheckForReversedSeqs` F (vs T)
- **Purpose:** never documented. The name suggests shorter reads or a shorter
  amplicon than `sdm_miSeq_ITS.txt` expects.
- **Used for:** 7 analyses in 6 projects (4 ITS2, 2 ITS1, 1 ITS1_eukaryome),
  run between 2024-12-18 and 2026-04-02.

## sdm_miSeq_ITS_forward.txt

- **Region:** ITS1 / ITS2
- **Added:** 2024-11-30 ("Allow for forward only ITS2 process")
- **Was used:** only when an admin chose it from the dropdown.
- **Retired:** 2026-12-09, after being marked for deletion in
  `lotus3_parameters.json` on 2026-12-08 (commit `8599bc7`).
- **Differs from `sdm_miSeq_ITS.txt`:**
  - `minSeqLength` / `*minSeqLength` 90 (vs 110)
  - `minAvgQuality` 25 (vs 27)
  - `RejectSeqWithoutRevPrim` F (vs T): reads are kept when the reverse
    primer can't be found; the forward primer is still required
- **Purpose:** per its commit message, a "forward only" ITS2 run. Not
  documented further.
- **Used for:** 2 ITS2 analyses in 2 projects, run on 2024-11-30 and
  2025-01-29.

## sdm_miSeq2_250.txt

- **Region:** SSU
- **Added:** 2024-12-17 ("Add sdm_miSeq2_250 for SSU analysis")
- **Was used:** only when an admin chose it from the dropdown.
- **Retired:** 2026-12-09, after being marked for deletion in
  `lotus3_parameters.json` on 2026-12-08 (commit `8599bc7`).
- **Differs from `sdm_miSeq2_SSU_Spun.txt`:**
  - `TruncateSequenceLength` 250 (vs -1, no truncation)
  - `RejectSeqWithoutRevPrim` T (vs F): both primers must be found
- **Purpose:** truncating SSU reads to 250bp.
- **Known problem:** until 2026-11-23 (commit `b79967b`) the truncation line
  was misspelled as `TruncateSequenceLengt:`, so sdm ignored it and **no
  truncation happened**. Its only recorded run predates the fix: it ran like
  `sdm_miSeq2_SSU_Spun.txt`, except that it required both primers.
- **Used for:** 1 SSU_dada2 analysis, run on 2025-06-19.
