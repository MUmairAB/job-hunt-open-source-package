# Lever native-control inspection contract

Version 1 inspects unmodified saved HTML from one exact Lever application URL.
The caller supplies the expected SHA-256 from the capture. The inspector checks
the bytes and exact application URL before parsing. Only canonical HTTPS apply
URLs on the US and EU Lever job hosts are in scope. The URL identifies the
captured posting. Inspection performs no browser actions or network requests.
The recorded URL and hash pair comes from the caller's capture receipt. A URL
shape check alone proves neither provider provenance nor permission to automate.

The [synthetic workshop form](../tests/fixtures/lever-native/wrapped-controls.html)
uses original text, fields and values. It reflects structural patterns observed
in two privately retained Lever copies. They include named controls with
wrapping labels and no IDs, provider question containers, shared names for
choice options, a checkbox group with a free-text alternative, and hCaptcha.
The fixture and expectations are development contracts without human review.
No employer HTML is included.

The result preserves the SHA-256 and exact logical URL, form count and original
form ID, candidate controls, hidden controls as a count, blockers and challenge
indication. Each candidate preserves the original control name and ID where
present, native kind, one-based occurrence within its name and kind in the
selected form, visible label as represented in HTML, exact declared value,
group question and descriptive context. A select keeps its option labels and
declared values, including empty values. The inventory records whether HTML
declares a control required. Group validation and rendered visibility require
independent evidence. Whitespace in label text follows HTML text presentation.
Declared attribute values retain their decoded text and whitespace.

| Case | Expected observation |
| --- | --- |
| Wrapped and explicit labels | Retain the label and source name while recording the original ID when present. A missing ID alone does not create a blocker. |
| Native single and multiple choices | Keep all same-name controls in document order. Preserve option values, the common question, and disclosures. |
| Checkbox and text with one name | Keep both native kinds and report unresolved group validation. |
| Ambiguous identity or form scope | Refuse a duplicate scalar name or option mapping, conflicting labels, multiple forms, and explicit cross-form associations. |
| Challenge | Preserve structural and provider resource indications from the original bytes. An absence of static markers leaves the challenge state unknown. |
| Input binding | Refuse a nonmatching input hash, malformed HTML or a URL outside the exact Lever apply shape. |

This is a partial static inventory. It supplies no fill plan or authorization.
Unknown groups and challenge evidence stay unresolved. Existing strict form
inspection and saved-browser behavior remain unchanged. These checks establish
neither hosted-form compatibility nor field-fill accuracy.
