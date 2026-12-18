# Chrome extension

The Chrome extension saves the job posting in the current tab to your local
workspace and shows how well it fits: the fit score, matched skills with their
evidence IDs, missing skills, filter results and the people you know at the
employer. It talks only to `jhc serve` on `127.0.0.1`; it sends nothing to any
other server, and the server never fetches the posting's address.

The extension's manifest requires Chrome 116 or later; the browser test uses
Chromium 159. Other Chromium browsers that load unpacked extensions are
untested. The extension is not published in the Chrome Web Store.

## Install and pair

1. Start the local interface, for example on the demo workspace:

   ```sh
   uv run jhc serve --config jhc-demo/config.toml
   ```

2. Open `chrome://extensions`, turn on **Developer mode**, choose **Load
   unpacked**, and select the `extension/` folder of this repository. For a
   package installation, `jhc extension path` prints the folder to select.
3. In another terminal, create a pairing code with the same configuration:

   ```sh
   uv run jhc extension pair --config jhc-demo/config.toml
   ```

4. Click the extension's toolbar button, enter the address that `jhc serve`
   printed (`http://127.0.0.1:8765` by default) and the code, and choose
   **Pair**.

A code works once and only for 10 minutes. Five wrong codes end it, and a new
code ends any earlier unused one. Pairing the same extension again replaces its
earlier token.

## Save a posting

Open a posting and click the toolbar button. The extension reads the tab once,
then shows the employer, title, location, address and text for you to check and
edit before you choose **Save job**. Text you select before clicking comes
first. Otherwise the extension prefers the page's structured job data
(schema.org `JobPosting`), which many applicant-tracking boards publish. Without
it, the extension takes:

- the title from the page's `og:title` metadata, its first heading, the first
  line of a selection of several lines, or the tab title;
- the employer from the `og:site_name` metadata or a tab title such as "Job
  Application for Platform Engineer at Example Company";
- the text from the page's description section, then all visible text.

Saving uses the same path as `jhc import-text`, so a posting you save again
updates the same job. Saved postings need an `https` address. Each address is a
reference only and is never fetched.

After saving, the popup shows the job's fit against your confirmed evidence.
Until a local model extracts the posting's fields, its skills come from a keyword
scan of the text and filters such as location may be unclear; the popup names
the `jhc extract` command to run. Opening the popup again on a posting saved at
the same address shows its current fit.

**Paste the posting instead** clears the form so you can paste text and type the
details yourself. It keeps the open tab's address as the posting address, since the
popup closes when you click the page; the address is a reference and is never
opened. Use it on LinkedIn and Indeed: the extension never reads their pages,
including their country domains, `lnkd.in` links, translation and AMP proxies, and
archived copies whose address contains theirs. It checks the address again inside
the page before reading anything. There the popup opens on the paste form with the
tab's address filled in: copy the posting's text, click the toolbar button, paste
the text and fill in the title and employer.

## Privacy and boundaries

- The extension asks for the `activeTab`, `scripting` and `storage`
  permissions, and host access only to `http://127.0.0.1`. It declares no
  content scripts, so it reads a page only after you click its button, and only
  that tab.
- Captured page content is treated as untrusted data. The server limits its
  size and parses it; the popup displays it as plain text.
- Pairing stores a random token in the extension's local storage and only its
  SHA-256 hash in the workspace database. The token is accepted only from the
  extension that paired, and only on the extension's own routes; it opens no
  other route. Web pages cannot use those routes, and requests from an unpaired
  caller never change the database.
- Other installed extensions are outside this boundary. An extension that may
  read every site can read an open workspace tab, as it can any other page.
- **Unpair** in the popup revokes the token while `jhc serve` is running;
  otherwise it only removes the token from the extension and says so.
  `jhc extension list` shows paired extensions and `jhc extension revoke ID`
  revokes one from the terminal.

The extension does not extract fields, draft text or fill application forms.

## Checks

An optional browser test loads the unpacked extension in Chromium against the
local web server, built as `jhc serve` builds it, on a demo workspace. It pairs
the extension, reads seven synthetic pages, saves a posting, and checks the fit,
contacts, the LinkedIn refusals, the paste form's address and unpairing. It also
checks that an extension page cannot fetch the workspace page while the workspace
still loads in a tab.
The test needs the optional `browser` dependencies:

```sh
uv sync --locked --extra browser
uv run playwright install chromium
uv run pytest --run-browser tests/test_extension_browser.py
```

The synthetic pages are served from `127.0.0.1`, which the extension may already
read, and the test opens the popup in a tab and drives it there. The toolbar
click, and with it reading other sites through `activeTab`, is not tested
automatically. On the six synthetic postings, capture found the correct title
for all six and the correct employer for five; the sixth names its employer only
in a generic tab title, so the employer is left for the user. It refused the
sign-in page.

On 7 December 2026, three current public postings were spot-checked, one from
each of a Greenhouse, a Lever and an Ashby board in the bundled directory. Each
posting was found through its board's public API, opened in Chromium, and read
with the extension's page reader directly rather than through the toolbar
button; the results were not saved as a report. All three gave the correct title
and employer and left the application form out of the text. The Lever and Ashby
pages published structured job data, including the location; the Greenhouse
page did not, so its location was left for the user to enter. Three pages show
that the fallbacks work on current board layouts; they are not a measure of
accuracy across sites.
