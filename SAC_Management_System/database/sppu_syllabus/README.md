# Official SPPU syllabus data

Each CSV here is transcribed from an official Savitribai Phule Pune University
syllabus PDF. Import it from **Admin → SPPU Syllabus → (pattern) → Import file**,
check it against the PDF, then **Verify** each class/semester and **Publish**.

| File | Classes | Official source (collegecirculars.unipune.ac.in) |
|---|---|---|
| `bsc_computer_science_nep2024.csv` | FYBCS Sem I–II, SYBCS Sem III–IV | `Syllabus2024/F.Y.B.Sc. (Computer Science) NEP_23042025.pdf` (structure, pages 4–5); `Syllabus2025/S.Y.B.Sc. (Computer Science)_17062025.pdf` (structure, pages 6–7) |
Notes taken from those PDFs:
- FY: Subject 1 (Computer Science), Subject 2 (Mathematics) and Subject 3 (Electronics) are all compulsory.
- From SY, Computer Science is the Major and the student selects **one** of Mathematics or Electronics
  as the Minor ("Continue option" note). The minor theory and practical share the official codes
  CS-241-MN-T / CS-242-MN-P (Sem III) and CS-291-MN-T / CS-292-MN-P (Sem IV).
- The CS-coded OE courses are offered to students of other faculties; B.Sc. (Computer Science)
  students take their Open Elective from the University Basket, so OE has no fixed code here.
- Sem IV SEC: Computer Networks (SEC-251-CS-P) **or** Statistical Analysis using R Software (SEC-252-CS-P).

Other faculties and classes stay **Pending Syllabus Verification** until their official PDFs are
imported and verified by the college.

## Faculty CSV export

The faculty CSVs, `complete_sppu_syllabus.csv`, `syllabus_summary.csv`,
`missing_syllabus_report.csv`, `source_trace.csv`, and `source_processing_report.csv`
were produced from the four supplied faculty ZIP archives. `sppu_syllabus_export.zip`
bundles these files with `syllabus_extraction_report.md`.

The BCS export preserves every row from `bsc_computer_science_nep2024.csv` and adds
the verified third year courses. The BCA CSV contains only the required header
because no BCA syllabus was supplied. Some supplied BA language PDFs require
visual transcription; their unverified titles are listed in the missing report.
Faculty CSVs are import inputs for the admin syllabus workflow. They are not
automatically published to the student subject picker.
