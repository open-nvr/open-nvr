<!--
Copyright (c) 2026 OpenNVR
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# AI tool usage policy

You may use AI tools to help you contribute to OpenNVR. You are responsible for everything you submit, you must understand it, and you must tell us when a substantial part of it was generated.

This policy covers code, documentation, issues, reviews and security reports in every repository under the `open-nvr` organisation. It also covers applications to mentoring programmes such as Google Summer of Code.

## How the project itself uses AI

A substantial share of OpenNVR's code was written with AI coding assistants, directed by the maintainers. The architecture, the threat model and the interface designs are the maintainers' own. A maintainer reads and tests every change before it is merged, and CI runs unit, end-to-end and upgrade tests on each one. The rules below apply to maintainers as well as to everyone else.

## Rules for contributions

1. **You are the author.** Whatever tool produced a change, the person who opens the pull request answers for its correctness, its security and its licence. "The model wrote it" is not an explanation we accept in review.
2. **Understand what you submit.** Be ready to explain any line of your change and why it is right. A reviewer may ask you to, and a change you cannot explain will be closed.
3. **Test it yourself.** Run the change against a real or simulated camera before you ask for review. Generated tests that only restate the implementation do not count as tests.
4. **Disclose substantial use.** If an AI tool generated a substantial part of a pull request, say so in the pull request description and name the tool. Completion of a line or two, spelling fixes and translation help do not need disclosure. Commit trailers are not required.
5. **Keep changes small and reviewable.** A large generated change costs a reviewer more time than it cost you. Split it, and open no more than two pull requests at a time until some of your work has been merged.
6. **Respect licences.** Do not submit generated output that reproduces code you have no right to contribute. The [contributor licence agreement and DCO](CONTRIBUTING.md#licensing-of-contributions-cla--dco) apply to generated code exactly as they do to code you typed.
7. **Take extra care with security-sensitive code.** Changes to authentication, permissions, audit logging, cryptography, the sovereignty gates or network-facing parsers need a written description of the design in your own words, and get a second maintainer's review.

## Talking to people

Write issues, review comments, discussion posts and chat messages yourself. Using a tool to fix your grammar or translate into English is fine. Pasting a model's answer as if it were your own view is not, and neither is replying to a reviewer with generated text.

Do not open issues or security reports that an AI tool produced and you have not verified. A security report must include steps you have reproduced yourself. See [SECURITY.md](SECURITY.md).

## Applicants to Google Summer of Code and similar programmes

- Write your proposal in your own words. Disclose any use of AI in it.
- We weigh a merged contribution and a conversation with you more than proposal text. Expect a video call in which you walk a mentor through your own code.
- During the programme you may use AI tools under the rules above. Your project's scope assumes that you do, and that you can explain and maintain everything you submit.
- If we apply under an umbrella organisation, its AI rules apply as well. Where the two differ, follow the stricter one.

## What happens when the policy is not followed

A maintainer will ask for the missing disclosure or explanation first. Repeated unverified or unexplained submissions will be closed without detailed review, and persistent cases are handled under the [code of conduct](CODE_OF_CONDUCT.md).

Questions about this policy go to [GitHub Discussions](https://github.com/open-nvr/open-nvr/discussions) or [Discord](https://opennvr.org/discord).
