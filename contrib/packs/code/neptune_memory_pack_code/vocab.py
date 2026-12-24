"""IRIs the pack uses. Standard terms wherever one exists; four local terms where none does.

The vocabulary is published in code-links.ttl and the rules for a valid link in
code-links.shacl.ttl. These constants are the same terms for the Python code;
tests/test_vocabulary.py keeps them equal."""
MEMORY = "http://aws.amazon.com/neptune/memory/vocab#"
OA = "http://www.w3.org/ns/oa#"
SCHEMA = "https://schema.org/"
DCTERMS = "http://purl.org/dc/terms/"
OSLC_RM = "http://open-services.net/ns/rm#"
SEC = "https://w3id.org/security#"

CODEBASE = SCHEMA + "SoftwareSourceCode"          # schema.org
CODE_REPOSITORY = SCHEMA + "codeRepository"
NAME = SCHEMA + "name"
ANCHOR = OA + "SpecificResource"                   # W3C Web Annotation
HAS_SOURCE = OA + "hasSource"
SOURCE_DATE = OA + "sourceDate"
IDENTIFIER = DCTERMS + "identifier"                # holds the SWHID (ISO/IEC 18670:2025)
IS_PART_OF = DCTERMS + "isPartOf"
DIGEST = SEC + "digestMultibase"                   # W3C Data Integrity
CONSTRAINS = OSLC_RM + "constrains"                # OASIS OSLC Requirements Management 2.1
IMPLEMENTED_BY = OSLC_RM + "implementedBy"
VALIDATED_BY = OSLC_RM + "validatedBy"
MENTIONS = SCHEMA + "mentions"
# Local terms: no standard names a symbol, a rename-following hash, a tracked branch or a "target changed" state.
SYMBOL = MEMORY + "symbol"
SHAPE_DIGEST = MEMORY + "shapeDigest"
BRANCH = MEMORY + "branch"
ANCHOR_STATE = MEMORY + "anchorState"

RELATIONS = {"constrains": CONSTRAINS, "implementedBy": IMPLEMENTED_BY, "validatedBy": VALIDATED_BY,
             "mentions": MENTIONS}
# skos:Concept members of the scheme memory:AnchorState (see code-links.ttl).
STATES = {s: f"{MEMORY}anchor{s[0].upper()}{s[1:]}"
          for s in ("unchanged", "lineMoved", "changed", "moved", "gone", "pending")}
STATE_OF = {iri: s for s, iri in STATES.items()}
