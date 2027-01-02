# Collect notice sources

The collection manifest preserves how each notice entered the corpus so the team can explain its sources and reproduce preprocessing. Keep source bytes unchanged and document consent before importing participant email.

This protocol covers the research corpus. Keep notices submitted to the tracker, including all mail sent by the agent, out of research collection, annotation, evaluation and training. The storage notice covers processing and retention in the student's tracker. Confirmation in a terminal authorizes uploads from the selected mail connection to that paired service. Use the separate consent and review procedure below for voluntarily supplied research email. [Connect mail to the tracker](tracker.md#connect-mail-from-your-computer)

## Select sources

Use public faculty and academic-office notice pages with Vietnamese academic content. Record the actual page URL, institution, notice-body CSS selector, verified publication date, and any template/update group. Use only voluntarily supplied .eml files and keep consent records outside the repository. The corpus targets belong in the [course requirements](assignment.md).

The [root README](../README.md) owns collection and preparation commands. Run `uv run smartnotice collect-web --help` for options. The collector requests robots.txt before a page, checks redirected destinations, and separates requests by the configured interval or the site's larger Crawl-delay/Request-rate. It reads robots.txt again after a day. It stops on HTTP errors, unavailable robots rules except 404, responses other than `text/html` or `application/xhtml+xml`, encodings other than gzip and deflate, damaged compressed bodies, bodies above 5 MiB before or after decompression, and bodies that take over a minute to arrive. Stored source bytes and their hashes cover the decompressed HTML. It does not bypass authentication or retry denied requests.

Use `--domain-holdout` for reserved web notices and `--group-id` for known templates or update families. Do not select reserved test data after looking at model errors. Review duplicate grouping before freezing split assignments.

## Read university listings

[`sources.py`](../src/collectors/sources.py) configures four public listings, and [`articles.py`](../src/collectors/articles.py) turns one article page into text. Callers fetch every page through `WebCollector` with the listing as `allowed_origin`. No CLI command uses these adapters.

| Source | Listing | Publication date |
|---|---|---|
| `hcmus-student` | [HCMUS student information](https://hcmus.edu.vn/thong-tin-danh-cho-nguoi-hoc/), one page | Article |
| `uit-student` | [UIT student affairs](https://ctsv.uit.edu.vn/loai-bai-viet/thong-bao-0) | Article |
| `ueh-training` | [UEH training](https://daotao.ueh.edu.vn/category/tin-tuc/) | Listing entry |
| `ueh-student` | [UEH scholarships](https://dsa.ueh.edu.vn/hoc-bong/) | Article |

A keyword rule on the title limits requests to likely student tasks. It misses relevant titles that use other words, so its output is not a representative sample of a site. `parse_article` rejects a page with one of these codes:

| Code | Meaning |
|---|---|
| `body_selector_mismatch`, `title_selector_mismatch` | The page does not have exactly one body or title. Check the site layout. |
| `excluded_title`, `outside_academic_scope` | The article title fails the keyword rule. |
| `personal_roster` | A table lists student IDs or birthdates. |
| `staff_administration` | The text assigns work to university units. |
| `no_action_prose` | No instruction remains outside links and attachments. |
| `oversized_body` | The body has more than 5,000 HTML tags. |

The roster check reads table cells of up to 60 characters. One student ID or birthdate is enough when the table also has a name header, and two are enough otherwise. Numbers labeled as an account, phone, meeting, amount or example do not count. Lists of students in paragraphs, long cells or images can pass, and an unlabeled phone or account number beside a student ID field can cause a rejection. Privacy review still applies.

An accepted article can carry warnings. `attachment_context_review` means that the text mentions an attachment or links to a document file, `merged_table_cells` that a table may read in the wrong order, and `replacement_character` that some characters were lost. Dates from these pages are unverified candidates. Do not copy one into `reference_date` before checking it on the source page.

## Follow listings in the background

[`WebFeed`](../src/app/web_feed.py) polls the listings from one thread per source and shares the results in memory. The [tracker service](tracker.md#show-school-notices) starts it for the sources named in `SMARTNOTICE_SOURCES`. Any other caller owns the HTTP client and the lifetime of the feed:

```python
with httpx.Client(timeout=20) as client:
    feed = WebFeed(client, {"uit-student": SOURCES["uit-student"]})
    feed.start()
    ...  # Read feed.status("uit-student") and feed.notices("uit-student").
    feed.stop()
```

`stop` returns `False` when a request outlasts its timeout. That thread ends with the request, and closing the client in the meantime is not recorded as a failure.

A cycle runs every 30 minutes by default and at least ten minutes apart. It reads up to three listing pages, stops at an older one that fails, follows the 15 newest eligible links and requests at most 15 articles, unread ones first. A source holds up to 30 pages, so a notice stays available after it leaves the listing.

Comparison uses the redacted title and the prepared text. `revision` rises when either changes, because a school may announce an extension only in the title. A new page counter, script, posting date or redacted phone number leaves it unchanged. A page whose last two requests both returned 404 or 410 is marked `removed` and stays readable, because a missing page does not cancel a task.

| State | Meaning |
|---|---|
| `starting` | The first cycle is running. Notices appear as each article is read. |
| `ok` | The last cycle finished. `skipped` counts the pages that the cycle could not use by reason. |
| `stale` | The last cycle failed. Earlier notices remain available. |
| `error` | The last cycle failed and no notice is available. |
| `blocked` | Robots rules exclude the listing or every article. The next check follows a day later. |

While no request may be sent to the site, `paused_until` holds the end of the pause, and the state keeps describing the last cycle. The site can ask for a pause with a 429, `Retry-After` or a robots.txt that answers with a client error such as 403. A robots.txt that is unreachable, damaged, too large or answers with a server error pauses requests for one minute, unless the site sends `Retry-After`. A [submitted page](tracker.md#add-a-school-page) can cause a pause too.

One unusable article keeps its last accepted text and does not affect other articles. The cycle fails in these cases:

- The first listing page or robots.txt fails.
- Any page answers 429 or sends `Retry-After`.
- No article can be fetched. Three server or network failures before the first fetched article end the cycle early.
- At least three articles are fetched and none matches its configured layout.

A site that goes down after the first fetched article is reported in the next cycle. `code` holds `http_` and the status, or one of `network_error`, `layout_changed`, `redirect_refused`, `unsupported_content`, `invalid_response`, `robots_denied` and `internal`. Repeated failures double the delay up to six hours. A 403 listing waits six hours at once. `Retry-After` can extend a delay up to one day.

`invalid_response` means an oversized or damaged page. `skipped` uses the rejection codes above and these failure codes, plus `duplicate` for a repost with the same title and text or a second link to the same page, and `too_long` for text above 16,000 characters.

The feed does not extract events. Automatic redaction precedes every comparison, but no person reviews these notices. Decide on that review before sending them to a model or publishing them.

**A user can already send one page to the model.** When a user [submits the address of a school page](tracker.md#add-a-school-page), the tracker sends its redacted, unreviewed text to the configured extractor. This includes a copy that the feed read earlier.

## Review the manifest

Collectors write content-addressed files and `data/raw/manifest.jsonl`. Email references and automatic thread IDs are hashed before entering prepared records. Add `pii_names` privately to a manifest entry when known names need masking. Supply a web `reference_date` only after verifying it on the source page. A missing date remains missing.

Record institution and sampling decisions in the private collection log. The executable manifest fields are defined in the [data contract](interface.md). Do not add unreviewed scraped data to the synthetic example manifest.

## Inspect prepared text

Check that MIME decoding preserved Vietnamese characters, quoted replies and signatures were removed, and table header/value lines retained the action/date relationship. The parser falls back to HTML for blank plain-text alternatives, respects multipart/related roots, and excludes MIME attachments. It separates English/Vietnamese reply boundaries and HTML quotes while preserving the outer author's inline replies. Institution-specific forwarding and merged table headers still require review. Check `parser_warnings` when fallback codecs or replacement characters were used.

Automatic privacy filtering masks email addresses according to the selected policy, supplied/recognized student and staff names, student IDs, phone numbers, labeled birthdates, identity/account numbers, home addresses, and credentials. URL query filtering handles sensitive parameter names and private email values after URL decoding. URLs stay in both the text and `attachments`; no link is fetched. Academic dates, class codes, and BMP symbols remain available for annotation; the [data contract](interface.md#keep-offsets-stable) explains why emoji outside the BMP are removed. Every prepared document retains `privacy_review_required=true`; automated matching does not establish anonymity. Review body names, unlabeled IDs, URL paths/fragments, and free-form personal details before exporting tasks. Fix privacy defects in the source preparation settings and regenerate offsets before annotation.

The tracker and the mail agent set `PrivacyRules.personal_mail` for email. This also masks a greeting by the recipient's given name, a short name after the closing, the account name of a private address, passcodes, and passwords after labels such as `Mật khẩu đăng nhập`. Codes are masked only after a label, as in `Mã xác nhận: 482913` or `Your verification code is 482913`. A code written before its label or split by a space, as in `482913 is your code` or `482 913`, stays visible. `smartnotice prepare` leaves it off, because different text would invalidate the offsets of existing annotations. Search corpus text for passwords and personal greetings during privacy review.

## Review email retention

The private JSON configuration accepts `student_names`, `student_emails`, `student_ids`, `student_domains`, and `public_emails`, each an array of nonempty strings. Empty arrays add no rules; in particular, an empty `student_domains` array does not remove built-in student domains. Keep populated configurations in private storage. The root README owns the commands and links to an empty template.

The default `all` policy masks email addresses except explicit `public_emails`. A public exception takes precedence even if the same address appears in `student_emails`; review overlapping entries. `legacy` reproduces the supplied cleaner's address decisions, in this order:

| Decision | Reason code | Behavior |
|---|---|---|
| Explicit public contact | `explicit_public` | Retain |
| Explicit student/private address | `explicit_private` | Mask |
| Class/group local-part pattern | `group_local_part` | Retain, even on a personal/student domain |
| Built-in personal domain | `personal_domain` | Mask |
| Built-in/configured student domain | `student_domain` | Mask |
| Local part containing 7–12 consecutive digits | `numeric_local_part` | Mask |
| None of the private rules matched | `not_matched_private_rule` | Retain as a review candidate |

The exact patterns and domain sets live in [`privacy.py`](../src/preprocessing/privacy.py). The last rule permits unknown domains and individual institutional addresses; it does not establish that they are official contacts. Select the legacy policy explicitly and review its output before sharing.

The local audit scans headers and decoded bodies, including quotes but excluding MIME attachments. It deduplicates identical raw sources, counts documents containing each address, includes configured public contacts absent from the corpus with a zero count, and reports parser failures by source hash. CSV rows retain addresses, decision reasons, and `review_required=true`; keep the whole report private. The audit does not import email, grant consent, or add candidates to `public_emails` automatically.

The email-cleaning implementation is the work of the SmartNotice team.

MIME decoding, footer handling, and normalization are implemented in [`mime.py`](../src/parsers/mime.py), [`boilerplate.py`](../src/parsers/boilerplate.py), and [`text.py`](../src/preprocessing/text.py). Thread separation, URL handling, and privacy filtering are implemented in [`thread.py`](../src/parsers/thread.py), [`links.py`](../src/preprocessing/links.py), and [`privacy.py`](../src/preprocessing/privacy.py). Their regression tests use synthetic inputs in [`tests/`](../tests/). The [data contract](interface.md) defines source provenance, dates, document boundaries, and annotation offsets.

## Record evidence

For each collection run, retain the manifest, collection date, source selection method, consent record references, parser decisions, quality output, and split assignment file in controlled storage. Record failed sources and exclusion reasons in the collection log. Share reviewed aggregates and source descriptions rather than participant source files.
