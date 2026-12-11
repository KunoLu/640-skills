# Maestro flow assets

Read this file when generating or updating `maestro/flow/` YAML. The [report contract](report-contract.md) owns native report names, evidence, and rerun closure.

## Visual evidence

Open a real rendered PNG, key frame, or equivalent actual frame. Inspect it for clipping, broken wrapping, and overflow. Retain the screenshot path, or the actual cause when capture is impossible. Do not substitute DOM or source code for that inspection. A view hierarchy can explain a selector. It cannot prove the screen is visually intact.

## Asset rules

- Store repo-resident flows in `maestro/flow/` with a `.yml` extension.
- Use English names for file names and Maestro `name` fields.
- Use lower-kebab-case for a business scenario, for example `maestro/flow/login-success.yml`.
- Use `maestro/flow/smoke.yml` only for the full regression / smoke flow.
- When iOS and Android need materially different flows, use `maestro/flow/ios/` and `maestro/flow/android/`. Platform smoke may use `maestro/flow/ios/smoke.yml` and `maestro/flow/android/smoke.yml`.
- Keep one maintainable flow per business scenario unless the project already has a stronger Maestro architecture.
- Add a short trace comment near the top: source BDD feature path, scenario name, platform scope, and run mode.
- Do not generate a fragile flow when stable selectors, deterministic data, launch state, permissions, or test accounts are unavailable. Report `Maestro Flow Assets: blocked` and list the missing fact.
- Keep secrets out of flow files. Use environment variables or project-approved test secret injection.
- Use nested flows only when they remove real duplication and remain readable.

## BDD mapping

- Map `Given` to deterministic app state, fixtures, launch arguments, deep links, or setup steps.
- Map `When` to user actions such as `tapOn`, `inputText`, `scrollUntilVisible`, `back`, `swipe`, or a nested subflow.
- Map `Then` to a visible, accessible, persisted, or emitted outcome such as `assertVisible`, `assertNotVisible`, or a stable post-action screen.
- Prefer accessibility identifiers and stable user-visible labels. If a critical control has no stable selector, propose the minimal selector addition and stop unless the user approved a product-code change.
- After a visible assertion, still open the captured PNG or key frame and inspect clipping, wrapping, and overflow.

Example header:

```yaml
appId: com.example.app
name: Login Success
tags:
  - mobile
  - smoke
---
# BDD: features/authentication/login.feature :: Scenario: 已注册用户使用正确密码登录
# Platform: ios
# Mode: full-stack
- launchApp
- tapOn: "Email"
- inputText: "${MAESTRO_TEST_EMAIL}"
- tapOn: "Password"
- inputText: "${MAESTRO_TEST_PASSWORD}"
- tapOn: "Login"
- assertVisible: "Home"
```

The Chinese text in the trace comment is the source scenario name. Do not translate it away from the `.feature` file.
