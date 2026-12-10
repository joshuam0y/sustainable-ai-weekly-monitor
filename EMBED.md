# Embed the news feed on the Incubator site

The Courses & Programs finder on the [Student Pathway](https://sustainabilityincubator.northeastern.edu/living-lab/student-pathway/) page is an iframe inside a Divi Code module (`et_pb_code`). This feed uses that same pattern: the WordPress page only holds an iframe (and a few lines of script). The stories, the category chips, and the styling all live on GitHub Pages, so a scan can republish the widget without anyone editing WordPress.

The widget shows the latest stories, with chips for All, Northeastern, Scope 3 AI audits, Scope 3 cloud, and Conversation, plus a **See all news** link to the full report. It posts its height to the parent page so the frame grows and shrinks with the list. If the script below is removed, the frame stays 640px tall and scrolls inside, which is the same idea as the programs finder (`height: 75vh`, with a minimum and a maximum).

Use a **Code** module. Do not paste this into a Text module. Text modules rewrite HTML and can delete the iframe or the script.

## Snippet

Paste this into the Code module as-is. One widget per page.

```html
<iframe id="sustainable-ai-news" title="Sustainable AI news" src="https://joshuam0y.github.io/sustainable-ai-weekly-monitor/embed.html" style="width:100%;height:640px;min-height:320px;border:1px solid #ddd;border-radius:8px;display:block;" loading="lazy"></iframe>
<script>
(function () {
  var frame = document.getElementById("sustainable-ai-news");
  if (!frame) return;
  window.addEventListener("message", function (event) {
    if (event.origin !== "https://joshuam0y.github.io") return;
    var data = event.data;
    if (!data || typeof data !== "object") return;
    if (data.source !== "sustainable-ai-weekly-monitor" || data.kind !== "height") return;
    if (event.source !== frame.contentWindow) return;
    var height = Number(data.height);
    if (!isFinite(height) || height < 160 || height > 4000) return;
    var next = Math.ceil(height);
    // Ignore a 1–3px echo. The frame's border and rounding are that small;
    // a real filter change is much larger. Without this, the frame can
    // grow a couple of pixels on every message and never stop.
    if (Math.abs(next - frame.clientHeight) <= 3) return;
    frame.style.height = (next + 2) + "px";
  });
})();
</script>
```

Optional query string on the iframe `src`:

| Parameter | Effect |
|---|---|
| `n` | How many stories to show, from 1 to 20. Default 8. Example: `embed.html?n=6` |
| `category` | Open on one chip: `northeastern`, `scope3_ai_audit`, `scope3_cloud`, or `conversation` |

Example: `https://joshuam0y.github.io/sustainable-ai-weekly-monitor/embed.html?n=6&category=northeastern`

## Divi 4

1. Edit the page with the Divi Builder (the classic builder, not the block editor).
2. Add a row with one column, then add a **Code** module. It is under the module list, not a Text module.
3. Paste the snippet into the code content box. Leave shortcode processing off if that switch is showing.
4. Publish, then open the page in a normal browser tab. The builder preview often does not run the resize script, and sometimes does not show the iframe at its real height.
5. The frame is 100% of the column. A full-width column matches the programs finder on the Student Pathway page.

## Divi 5

The Incubator site is already on Divi 5. The Student Pathway programs finder is a Code module in that builder (`et_pb_code` in the page HTML). The steps are the same:

1. Edit with the Divi 5 builder.
2. Add a **Code** module in the column where the feed should sit. Do not use a Text or Heading module.
3. Paste the same snippet.
4. Publish, then check the live page. The on-canvas preview is not a reliable check of iframe height.

## If WordPress removes the script

Some security plugins, and any account without the `unfiltered_html` capability, strip a `<script>` tag on save. The iframe is the part that matters, and this site already allows that: the programs finder is stored as a bare iframe. If the script disappears after you save, keep this and delete the script:

```html
<iframe id="sustainable-ai-news" title="Sustainable AI news" src="https://joshuam0y.github.io/sustainable-ai-weekly-monitor/embed.html" style="width:100%;height:640px;min-height:320px;border:1px solid #ddd;border-radius:8px;display:block;" loading="lazy"></iframe>
```

The list then scrolls inside the frame. Avoid `sandbox` on the iframe. It would block the links and the height message. Stick to `src`, `id`, `title`, `style`, and `loading`. Those are the attributes the programs embed already uses, plus `id` for the resize script.

The widget does not load fonts, cookies, or a script from anywhere except its own page. Article links open in a new tab. The frame background is white with a Northeastern red (`#C8102E`) accent, so it sits on the Incubator's white pages.
