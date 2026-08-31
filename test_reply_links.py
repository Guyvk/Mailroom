#!/usr/bin/env python3
"""One reply, two renderings, and neither may be able to lie.

    ./venv/bin/python test_reply_links.py

The reply box holds [words](url). Nobody receives that syntax: the text
part becomes "words <url>" and the HTML part becomes an anchor, both
generated from the same string at send time. The tests below are mostly
about the two ways that can go wrong.

  * They drift. Every case here asserts BOTH renderings, so a change that
    teaches one of them something has to teach the other.
  * The HTML part becomes a place to inject markup. A reply is often
    written by a model from a message a stranger sent, so escaping is not
    a tidiness question — and neither is which schemes may become an href.
"""

import html
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from mailroom import send_mail                          # noqa: E402

failures = []


def check(got, want, label):
    if got == want:
        print("  ok   " + label)
    else:
        print("  FAIL " + label)
        print(f"         got:  {got!r}")
        print(f"         want: {want!r}")
        failures.append(label)


def both(body, plain, html, label):
    check(send_mail.render_plain(body), plain, label + " — text")
    check(send_mail.render_html(body), html, label + " — html")


print("the ordinary case")
both("Grab a slot [here](https://bit.ly/Meet-Guy).",
     "Grab a slot here <https://bit.ly/Meet-Guy>.",
     '<div>Grab a slot <a href="https://bit.ly/Meet-Guy">here</a>.</div>',
     "a link mid sentence")

both("See [the full brief](https://notion.so/x) when you can.",
     "See the full brief <https://notion.so/x> when you can.",
     '<div>See <a href="https://notion.so/x">the full brief</a> '
     'when you can.</div>',
     "several words as the anchor")

both("Mail me at [this address](mailto:guy@example.com).",
     "Mail me at this address <mailto:guy@example.com>.",
     '<div>Mail me at <a href="mailto:guy@example.com">this address</a>'
     '.</div>',
     "mailto is a link")

print("text with no link is left exactly alone")
check(send_mail.render_plain("Thanks, that works.\n\nGuy"),
      "Thanks, that works.\n\nGuy", "plain is untouched")
check(send_mail.render_html("Thanks, that works.\n\nGuy"),
      "<div>Thanks, that works.<br>\n<br>\nGuy</div>",
      "newlines become <br> so a client stripping styles still breaks lines")

print("escaping — the reply is not allowed to write markup")
both("Use <b>bold</b> & things",
     "Use <b>bold</b> & things",
     "<div>Use &lt;b&gt;bold&lt;/b&gt; &amp; things</div>",
     "angle brackets and ampersands in the body")

check(send_mail.render_html('He said "no" & left'),
      '<div>He said &quot;no&quot; &amp; left</div>',
      "quotes are escaped too, so an attribute cannot be broken out of")

check(send_mail.render_html(
        '[x](https://e.com/a?b=1&c=2)'),
      '<div><a href="https://e.com/a?b=1&amp;c=2">x</a></div>',
      "an & inside a URL is escaped in the href")

print("what may not become a link")
for bad in ["javascript:alert(1)", "data:text/html;base64,PHN2Zz4=",
            "file:///etc/passwd", "vbscript:x"]:
    body = f"click [here]({bad})"
    scheme = bad.split(":")[0]
    check(send_mail.render_html(body),
          f"<div>click here ({html.escape(bad, quote=True)})</div>",
          f"{scheme}: is shown as text, never an href")
    check(send_mail.render_plain(body), f"click here ({bad})",
          f"{scheme}: is shown beside the words in the text part")

print("brackets must never reach a recipient — the bug from a real send")
both("Does this [link work](https://link link)",
     "Does this link work <https://link%20link>",
     '<div>Does this <a href="https://link%20link">link work</a></div>',
     "a space in the address is encoded, not left unmatched")

both("Read [the memo]( https://e.com/m )",
     "Read the memo <https://e.com/m>",
     '<div>Read <a href="https://e.com/m">the memo</a></div>',
     "space around the address is trimmed")

both("Just [these words]()",
     "Just these words",
     "<div>Just these words</div>",
     "an empty address leaves the words alone, with no brackets")

check("[" not in send_mail.render_plain("a [b](javascript:x) c"), True,
      "even a refused scheme shows no bracket in the text part")
check("[" not in send_mail.render_html("a [b](javascript:x) c"), True,
      "even a refused scheme shows no bracket in the html part")

print("the message that gets built")
original = {"subject": "Hi", "from": [{"email": "them@example.com"}]}
kw = dict(from_name="Guy", from_address="me@example.com")

one = send_mail.build_reply(original, "no links here", html=True, **kw)
check(one.get_content_type(), "text/plain",
      "no link means one part, even with html on — not two copies of "
      "the same words")

two = send_mail.build_reply(original, "a [link](https://e.com)",
                            html=True, **kw)
check(two.get_content_type(), "multipart/alternative",
      "a link with html on gives multipart/alternative")
parts = [p.get_content_type() for p in two.iter_parts()]
check(parts, ["text/plain", "text/html"],
      "plain first, html second — least-preferred first is what "
      "multipart/alternative means")
check(two.get_body(("plain",)).get_content().strip(),
      "a link <https://e.com>", "the text part carries the address")
check("<a href=\"https://e.com\">link</a>"
      in two.get_body(("html",)).get_content(),
      True, "the html part carries the anchor")

off = send_mail.build_reply(original, "a [link](https://e.com)",
                            html=False, **kw)
check(off.get_content_type(), "text/plain", "html off means one part")
check(off.get_content().strip(), "a link <https://e.com>",
      "and the link still reads correctly in it")

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nreply links: all checks passed")
