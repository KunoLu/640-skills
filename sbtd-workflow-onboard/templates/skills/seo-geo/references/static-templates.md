# Static templates

Local extract by KunoLu (2026-12-11) from upstream `SKILL.md` at `ab75cf514281af371962c3a8449cb2a3761fd2b9`. See [NOTICE](../NOTICE). Typed JSON-LD samples are in [schema templates](schema-templates.md).

## FAQPage schema

FAQPage schema is associated with about +40% AI visibility.

```json
{
  "@context": "https://schema.org",
  "@type": "FAQPage",
  "mainEntity": [{
    "@type": "Question",
    "name": "What is [topic]?",
    "acceptedAnswer": {
      "@type": "Answer",
      "text": "According to [source], [answer with statistics]."
    }
  }]
}
```

## Content structure

- Use an answer-first format: the direct answer is at the top.
- Keep a clear H1, then H2, then H3 hierarchy.
- Use bullet points and numbered lists.
- Use tables for comparison data.
- Keep paragraphs to 2-3 sentences.

## Meta tags

```html
<title>{Primary Keyword} - {Brand} | {Secondary Keyword}</title>
<meta name="description" content="{Compelling description with keyword, 150-160 chars}">
<meta name="keywords" content="{keyword1}, {keyword2}, {keyword3}">

<!-- Open Graph -->
<meta property="og:title" content="{Title}">
<meta property="og:description" content="{Description}">
<meta property="og:image" content="{Image URL 1200x630}">
<meta property="og:url" content="{Canonical URL}">
<meta property="og:type" content="website">

<!-- Twitter Cards -->
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{Title}">
<meta name="twitter:description" content="{Description}">
<meta name="twitter:image" content="{Image URL}">
```

Schema types to match the page: WebPage or Article for content, FAQPage for FAQ sections, Product for product pages, Organization for about pages, SoftwareApplication for tools and apps.

## Content checklist

- [ ] H1 contains the primary keyword
- [ ] Images have descriptive alt text
- [ ] Internal links point to related content
- [ ] External links have `rel="noopener noreferrer"`
- [ ] Content is mobile-friendly
- [ ] Page loads in under 3 seconds

## Report shell

```markdown
## SEO/GEO Optimization Report

### Current Status
- Meta Tags: ✅/❌
- Schema Markup: ✅/❌
- AI Bot Access: ✅/❌
- Mobile Friendly: ✅/❌
- Page Speed: X seconds

### Recommendations
1. [Priority 1 action]
2. [Priority 2 action]
3. [Priority 3 action]

### GEO Optimizations Applied
- [ ] FAQPage schema added
- [ ] Statistics included
- [ ] Citations added
- [ ] Answer-first structure
```
