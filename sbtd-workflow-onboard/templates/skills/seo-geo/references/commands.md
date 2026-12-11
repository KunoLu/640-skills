# Audit and validation commands

Local extract by KunoLu (2026-12-11) from upstream `SKILL.md` at `ab75cf514281af371962c3a8449cb2a3761fd2b9`. See [NOTICE](../NOTICE).

## Basic SEO audit

No API key is required.

```bash
python3 scripts/seo_audit.py "https://example.com"
```

Use this for a quick technical SEO check: title, meta, H1, robots, sitemap, and load time.

## Meta tags

```bash
curl -sL "https://example.com" | grep -E "<title>|<meta name=\"description\"|<meta property=\"og:|application/ld\+json" | head -20
```

Use this for a quick check of essential meta tags and schema markup.

## robots.txt

```bash
curl -s "https://example.com/robots.txt"
```

Use this to verify which bots are allowed or blocked. AI search engines must be able to crawl the site.

These bots should be allowed:

- Googlebot (Google)
- Bingbot (Bing/Copilot)
- PerplexityBot (Perplexity)
- ChatGPT-User (ChatGPT with browsing)
- ClaudeBot / anthropic-ai (Claude)
- GPTBot (OpenAI)

## Sitemap

```bash
curl -s "https://example.com/sitemap.xml" | head -50
```

Use this to verify sitemap structure and that important pages are listed.

## Keyword research

Use WebSearch. Do not invoke another Skill for this step.

```text
WebSearch: "{keyword} keyword difficulty site:ahrefs.com OR site:semrush.com"
WebSearch: "{keyword} search volume 2026"
WebSearch: "site:{competitor.com} {keyword}"
```

Record search volume and difficulty, competitor keyword strategy, long-tail openings, and international keyword conflicts. Example: "OPC" means industrial automation in English markets.

Paid DataForSEO helpers, when the user supplies credentials, keep their in-file usage strings under `scripts/`. Do not copy credentials into artifacts. The tool catalog is [tools and APIs](tools-and-apis.md).

## Validate and monitor

```bash
# Open Google Rich Results Test
open "https://search.google.com/test/rich-results?url={encoded_url}"

# Open Schema.org Validator
open "https://validator.schema.org/?url={encoded_url}"
```

Indexing:

```bash
# Google (use Search Console API or manual check)
open "https://www.google.com/search?q=site:{domain}"

# Bing
open "https://www.bing.com/search?q=site:{domain}"
```

Upstream named companion lookups such as a twitter skill or a reddit skill are not part of this bundle. Do not invoke them unless the user invoked that Skill. WebSearch remains available.
