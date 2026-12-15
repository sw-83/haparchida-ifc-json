# Security & Privacy Policy

## Local First
- **No network calls during conversion:** `haparchida-ifc-json` reads the IFC file and writes its outputs on your machine. It sends no model data, file hashes or telemetry anywhere, and it does not call any LLM; the review prompts in the outputs are for you to use.
- **Benchmark downloads only:** `benchmarks/fetch_and_run.py` is the only part that goes online. It downloads three public IFC models over HTTPS from the GitHub URLs listed in the script and in [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md). The downloads are not checked against fixed hashes; run the script only if you trust these sources.
- **No credentials:** the converter reads no tokens or keys. The only environment variable it reads is `SOURCE_DATE_EPOCH` (a fixed timestamp for repeatable output).

## Personal Data in Outputs
- The strict ifcJSON keeps the author and organization records of the source model (`IfcOwnerHistory`, `IfcPerson`, `IfcOrganization`). The light ifcJSON leaves owner history out, and the reconstructed IFC uses a placeholder owner history.
- Property values (for example COBie contact data) are copied into the outputs as they are.
- Check the outputs before you share them, and never attach confidential models to a public issue.

## Untrusted Files
IFC files are parsed by IfcOpenShell. Keep IfcOpenShell up to date and convert files from unknown sources in an isolated environment.

## Reporting a Vulnerability
Please report security issues privately via GitHub Security Advisories rather than opening a public issue with model data.
