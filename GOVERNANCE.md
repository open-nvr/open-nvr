# Governance

This page says who decides what in OpenNVR, how a decision is made, and how
a contributor becomes a maintainer. It describes how the project runs today.
It will change as the project grows; the last section says how.

## In short

OpenNVR is led by its maintainers. Most decisions are made in the open, on
pull requests, issues and RFCs, by agreement among the people doing the
work. When agreement cannot be reached, the lead maintainers decide.

## Roles

### Users

Anyone who runs OpenNVR. Users shape the project by reporting bugs, asking
for features and answering each other in
[Discussions](https://github.com/open-nvr/open-nvr/discussions) and on
[Discord](https://opennvr.org/discord). No sign-up or agreement is needed.

### Contributors

Anyone who has had a pull request merged, or who helps in another lasting
way: triage, documentation, translations, testing on hardware, reviews.
[CONTRIBUTING.md](CONTRIBUTING.md) says how to start. A contributor's review
on a pull request counts as input, whatever their role.

### Maintainers

Maintainers have write access. They review and merge pull requests, triage
issues, cut releases and handle security reports. A maintainer is expected
to:

- review in good time, and say so when they cannot;
- hold every change, their own included, to the rules in
  [CONTRIBUTING.md](CONTRIBUTING.md);
- keep security reports private until a fix is released;
- follow the [Code of Conduct](CODE_OF_CONDUCT.md) and uphold it.

### Lead maintainers

The lead maintainers are the project's founders. They set direction, own
the [roadmap](docs/ROADMAP.md), make the final call when maintainers do not
agree, and appoint and remove maintainers.

The current lead maintainers are [@xpertvoip](https://github.com/xpertvoip)
and [@surajrb](https://github.com/surajrb).

## How decisions are made

| Kind of decision | Where it happens | Who decides |
|---|---|---|
| A bug fix, a small feature, documentation | A pull request | One maintainer's review and merge. Nobody merges their own change without another maintainer's review, except to repair a broken `main` or release |
| A change to public behaviour, an API, the database or a default | A pull request, with the change described in `CHANGELOG.md` | A maintainer, after open objections are answered |
| A change to the architecture, a new subsystem, a change that breaks compatibility | An RFC in [`docs/rfcs/`](docs/rfcs/), discussed on its pull request | The lead maintainers, after the discussion |
| Roadmap and release contents | [docs/ROADMAP.md](docs/ROADMAP.md) and the release pull request | The lead maintainers |
| Licence keys that paid apps accept | The files listed in [`.github/CODEOWNERS`](.github/CODEOWNERS) | The code owners named there |
| A security fix | A private advisory; see [Security](#security) | The maintainers handling the report |
| A Code of Conduct report | In private | The lead maintainers |

We work by **lazy consensus**: a proposal that has been open for a
reasonable time with no unanswered objection is accepted. An objection needs
a reason and, where possible, another way to reach the goal. Silence is
agreement; "I do not like it" without a reason is not an objection.

When people still disagree after a real discussion, the lead maintainers
decide and write down why, on the pull request, issue or RFC where the
question was raised.

## Releases

Releases are cut from `main` by a maintainer. A release has a tag, a
changelog section and published images. The roadmap states the cadence the
project aims for. Which versions receive fixes is stated in
[SECURITY.md](SECURITY.md).

## Security

Vulnerabilities are reported in private and handled as
[SECURITY.md](SECURITY.md) describes: acknowledged within 48 hours, triaged
within seven days, and disclosed together with the fix. Fixes are prepared
in a private advisory, not on a public branch. Publishing an advisory is a
lead maintainer's decision. Reporters are credited unless they ask not to
be.

## Becoming a maintainer

There is no fixed number of contributions. Maintainers are people the
project already relies on. The lead maintainers look for:

- a record of good changes and good reviews over several months;
- sound judgement about what should not be merged;
- care for users: tests, upgrade paths, clear notes;
- the Code of Conduct kept, especially in disagreement.

Any maintainer may propose a contributor. The lead maintainers decide, and
the new maintainer is given access and listed in this file.

A maintainer who has not been active for six months may be moved to emeritus
status, with thanks, and can return by asking. A maintainer who breaks the
Code of Conduct or the project's trust, for example by leaking a security
report, can be removed by the lead maintainers.

## The project and its commercial licence

OpenNVR is dual-licensed: the platform is AGPL-3.0-or-later, the SDKs are
Apache-2.0, and a commercial licence is sold to businesses that cannot meet
the AGPL. [docs/LICENSING.md](docs/LICENSING.md) explains this, and
[docs/CLA.md](docs/CLA.md) is the agreement contributors to the AGPL parts
sign so that the project can offer both licences.

Two commitments follow from that arrangement:

- **The open-source edition is the product.** Features are not removed from
  the AGPL code to be sold back. Paid apps are built on the same public SDK
  that anyone can use.
- **Technical decisions are made here, in the open.** A paying customer can
  ask for a feature like anyone else; the change is still reviewed and
  merged under the rules on this page.

## Changing this page

A change to this page is proposed as a pull request and stays open for at
least seven days so that contributors can comment. The lead maintainers
approve it.

## Questions

Ask in [Discussions](https://github.com/open-nvr/open-nvr/discussions), or
write to **contact@opennvr.org** for anything that should not be public.
