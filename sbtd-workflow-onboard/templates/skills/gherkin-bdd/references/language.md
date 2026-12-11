# Language rules

Use this reference after the language decision in `SKILL.md`. Project convention wins over the first-file default.

- Existing `.feature` files define the language and keyword style for their bounded context or feature area.
- If no `.feature` files exist, write scenario titles, descriptions, and step text in Simplified Chinese by default.
- Use English Gherkin structural keywords by default: `Feature`, `Rule`, `Background`, `Scenario`, `Scenario Outline`, `Examples`, `Given`, `When`, `Then`, `And`, and `But`.
- Do not add `# language: zh-CN` when using English Gherkin keywords. Add it only when the project already uses localized Chinese Gherkin keywords or the user explicitly requests them.
- Avoid mixing keyword languages inside the same bounded context or feature area.
- Use the project's designated glossary for domain terms; otherwise use `GLOSSARY.md` at the project root. Check scenario vocabulary against it in the relevant bounded context. If definitions conflict, surface the conflict instead of silently changing the glossary or scenarios.
- An existing `CONTEXT.md` is read-only evidence, not a reason to start a migration during BDD work. If terms should be extracted, show the proposed terms and exact diff; wait for explicit approval. Do not rename or overwrite the legacy file automatically.
- Proper nouns and established domain terms may remain in their project vocabulary inside Chinese sentences.

## First-file example

```gherkin
Feature: 用户登录
  用户需要使用账号进入工作区，以便继续管理自己的配置。

  Scenario: 已注册用户使用正确密码登录
    Given 用户已经注册账号
    When 用户提交正确的邮箱和密码
    Then 用户进入自己的工作区
    And 页面显示当前登录状态
```
