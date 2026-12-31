<!--
Copyright (c) 2026 OpenNVR
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# OpenNVR: 2027 ideas list for Google Summer of Code

OpenNVR is applying to take part in Google Summer of Code 2027. This page lists the projects we would mentor. Participation is not confirmed until Google publishes the accepted organisations on 18 February 2027.

## About OpenNVR

OpenNVR is a free network video recorder for people and organisations who cannot hand their cameras to a vendor. It records and streams ONVIF and RTSP cameras from any maker, and runs object detection, licence plate reading and search on the operator's own machine, with no cloud account and no outbound connections by default.

The project began as an answer to the security failures of off-the-shelf recorders. Cameras sit on an isolated network behind a gateway. Every detector declares what it needs and is approved by the operator before it runs, and every inference is written to an audit trail. Detectors and applications are written against open interfaces with published SDKs, so you can add a model or an app without touching the core.

The server, detection pipeline and SDKs are Python. The web interface is TypeScript and React. The code is under AGPL-3.0-or-later, and the SDKs under Apache-2.0.

## Contacting OpenNVR

- **Chat:** [Discord](https://opennvr.org/discord). This is where mentors answer questions day to day.
- **Design questions:** [GitHub Discussions](https://github.com/open-nvr/open-nvr/discussions).
- **Bugs:** [GitHub Issues](https://github.com/open-nvr/open-nvr/issues).
- **Mentors:** Varun Pratap Singh and Suraj Raj Bhandari. Please ask in public channels, not by private message, so that others can learn from the answer.

## Getting started

You do not need a camera. OpenNVR can turn video files into RTSP cameras for development.

1. Read [CONTRIBUTING.md](../CONTRIBUTING.md) and follow "Setting up to contribute". Clone both repositories and build with `./start.sh build`.
2. Start the simulated cameras described in [FAKE_CAMERAS.md](FAKE_CAMERAS.md) and check that you can see live video and a recording.
3. Pick an issue labelled [`good first issue`](https://github.com/open-nvr/open-nvr/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22), say on the issue that you are taking it, and open a pull request.
4. Read the documents listed under the idea that interests you.

## Writing your GSoC application

- Get one change merged before you apply. We weigh that more than the proposal text.
- Talk to the mentors about your idea on Discord before you write it up.
- Break the work into milestones of about two weeks, each ending in a pull request that can be merged on its own.
- Say which weeks you are unavailable, and what else you are committed to over the summer.
- Read our [AI tool usage policy](../AI_POLICY.md). Write the proposal in your own words and disclose any use of AI in it.
- You may propose your own idea. Discuss it with a mentor first, so that someone has agreed to mentor it.

## Project ideas

| # | Idea | Length (hours) | Difficulty |
|---|---|---|---|
| 1 | Interface translations and a translator workflow | 175 | Easy |
| 2 | Audio event detection adapter | 175 | Intermediate |
| 3 | Detector benchmark on recorded footage | 175 | Intermediate |
| 4 | Reliable playback: audio and timeline gaps | 175 | Intermediate |
| 5 | Fall detection app on the App SDK | 175 | Intermediate |
| 6 | Spreading detection across several hosts | 175 or 350 | Hard |

### 1. Interface translations and a translator workflow

**Project description.** The web interface has English and French locale files, and a German translation has been requested ([#1419](https://github.com/open-nvr/open-nvr/issues/1419)). Many strings are still written directly in components, and dates and numbers are not formatted per locale. This project moves the remaining strings into the locale files, adds German and Hindi, formats dates and numbers by locale, and sets up a workflow that lets translators contribute without reading code.

**Expected outcomes.** No user-visible string outside the locale files. Complete German and Hindi locales. A language switcher in the interface. A CI check that fails when a locale is missing a key. A translator guide.

- **Skills:** TypeScript and React. Fluency in German or Hindi helps.
- **Difficulty:** Easy
- **Related readings:** `app/src/locales/`, [UI_GUIDELINES.md](UI_GUIDELINES.md)
- **Potential mentors:** Suraj Raj Bhandari; second mentor to be confirmed
- **Project length:** 175 hours

### 2. Audio event detection adapter

**Project description.** Every adapter OpenNVR ships today takes video frames. This project adds the first audio adapter. It recognises sounds such as breaking glass, alarms and dog barks from a camera's audio track with an openly licensed model (PANNs or YAMNet), running on a CPU.

**Expected outcomes.** An adapter that passes the conformance kit. The audio input shape added to the adapter SDK. Events on the bus and in the alerts inbox. Accuracy and CPU cost measured on a public dataset. Documentation.

- **Skills:** Python, ONNX Runtime, basic audio signal processing.
- **Difficulty:** Intermediate
- **Related readings:** [AI_ADAPTER_CONTRACT.md](AI_ADAPTER_CONTRACT.md), [CONTRIBUTING_ADAPTERS.md](CONTRIBUTING_ADAPTERS.md), the "Audio events" entry in [ROADMAP.md](ROADMAP.md)
- **Potential mentors:** Varun Pratap Singh; second mentor to be confirmed
- **Project length:** 175 hours

### 3. Detector benchmark on recorded footage

**Project description.** Choosing between detection models is currently done by trying them. This project builds a scripted benchmark that replays a labelled set of clips through each candidate detector and reports precision and recall per label and CPU cost per frame, side by side.

**Expected outcomes.** A command-line tool and a report format. A small openly licensed labelled clip set. Results for the detectors that ship today. A CI job that flags an accuracy regression.

- **Skills:** Python, object detection metrics, some OpenCV.
- **Difficulty:** Intermediate
- **Related readings:** [DETECT_CPU.md](DETECT_CPU.md), [FAKE_CAMERAS.md](FAKE_CAMERAS.md), the "eval harness" entry in [ROADMAP.md](ROADMAP.md)
- **Potential mentors:** Varun Pratap Singh; second mentor to be confirmed
- **Project length:** 175 hours

### 4. Reliable playback: audio and timeline gaps

**Project description.** Recordings from cameras that send H.264 video with G.711 audio do not play in the browser ([#227](https://github.com/open-nvr/open-nvr/issues/227)). The timeline shows gaps or unplayable regions when a camera drops frames or reconnects ([#229](https://github.com/open-nvr/open-nvr/issues/229), [#259](https://github.com/open-nvr/open-nvr/issues/259)). This project fixes playback for those cases and makes the timeline reflect what is on disk.

**Expected outcomes.** Browser playback for recordings with G.711 audio. Segment end times taken from wall-clock time. No unplayable regions on the timeline. End-to-end tests against simulated cameras that reproduce each case.

- **Skills:** FFmpeg and container formats, Python, TypeScript for the player.
- **Difficulty:** Intermediate
- **Related readings:** [ARCHITECTURE.md](ARCHITECTURE.md), [TESTING.md](TESTING.md), the three issues above
- **Potential mentors:** Suraj Raj Bhandari; second mentor to be confirmed
- **Project length:** 175 hours

### 5. Fall detection app on the App SDK

**Project description.** OpenNVR ships a pose estimation adapter but no application that uses it for safety. This project builds a fall detection app for care homes and workshops on the public App SDK. It watches chosen cameras, decides from pose over time that a person has fallen and not got up, and raises an alert with the clip.

**Expected outcomes.** An installable app in the catalog. A per-track inference budget so that it stays within a CPU limit. Measured false alarm and miss rates on a public dataset. A settings page and documentation.

- **Skills:** Python, pose estimation, event-driven programming.
- **Difficulty:** Intermediate
- **Related readings:** [FIRST_DETECTOR.md](FIRST_DETECTOR.md), [CONTRIBUTING_APPS.md](CONTRIBUTING_APPS.md), [BUILDING_EFFICIENT_APPS.md](BUILDING_EFFICIENT_APPS.md), [SDK_REFERENCE.md](SDK_REFERENCE.md)
- **Potential mentors:** Varun Pratap Singh; second mentor to be confirmed
- **Project length:** 175 hours

### 6. Spreading detection across several hosts

**Project description.** The detection pipeline starts a worker for every camera, so a second host would analyse every camera again. This project gives each instance a stable share of the cameras, so that a site can add hosts as it adds cameras. The design questions are set out in the roadmap: proving that every camera is covered, moving cameras when the number of hosts changes, and reporting a host that has failed.

**Expected outcomes.** A shard setting keyed on a stable camera ID, identical to today's behaviour by default. A check in the core that reports any camera no host has claimed. An alert when a host stops. A tested procedure for changing the number of hosts. Documentation for multi-host sites.

- **Skills:** Python, concurrency and distributed systems, Docker.
- **Difficulty:** Hard
- **Related readings:** "Horizontal sharding for Tier-0" in [ROADMAP.md](ROADMAP.md), `detect-pipeline/`, [ARCHITECTURE.md](ARCHITECTURE.md)
- **Potential mentors:** Varun Pratap Singh, Suraj Raj Bhandari
- **Project length:** 175 or 350 hours; the 175-hour version stops before changing the number of hosts
