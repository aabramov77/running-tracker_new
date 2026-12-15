# Running Tracker — Garmin attribution mockups

Prepared for the Garmin Connect Developer Program (Activity API, Starter) as
advance notice of the user interfaces that show Garmin device-sourced data
and Garmin brand features.

- **App:** Running Tracker, a web app for runners: training plan, run log,
  training load, AI coach, coach–athlete workspace.
- **Integration:** the athlete connects their Garmin Connect account (OAuth 2.0 PKCE).
  New running activities arrive through Activity Files push notifications (FIT).
  No historical backfill. Non-running activities are ignored.
- **Data in the screenshots:** all synthetic, from a local test instance. The
  Garmin runs report `deviceName` "Forerunner 965".
- **Language:** the UI is in Russian. English translations of the
  attribution strings are given below.

## Attribution strings

| UI text (Russian) | English | Where |
|---|---|---|
| `Garmin Forerunner 965` (`Garmin` if the device model is unknown) | same | next to each Garmin-sourced run; under the title of the run details; above the run detail charts as `Данные: Garmin Forerunner 965` ("Data: Garmin Forerunner 965") |
| `Данные частично получены с устройств Garmin` | "Data partly obtained from Garmin devices" | under every summary, chart, plan view or load figure that includes at least one Garmin-sourced run; absent when none is included |
| `Ответ учитывает данные с устройств Garmin` | "This answer takes into account data from Garmin devices" | under each AI coach reply whose input included Garmin-sourced data |
| `Garmin Connect` + official Garmin Connect app tile | same | the connection block in the profile, its button `Подключить Garmin Connect` ("Connect Garmin Connect") and its status lines |

The device model comes from the `deviceName` field of the Activity Files
notification. Attribution is plain text; the Garmin tag logo is not used.

## Screens

| File | Screen | How the API Brand Guidelines are followed |
|---|---|---|
| `01-run-log-desktop.png` | Run log (activity feed) | Title-level display: "Garmin [device model]" is next to the title of every Garmin run, above the fold. Manual runs carry no Garmin attribution. |
| `02-run-details-desktop.png` | Run details with charts | Secondary screen: "Garmin Forerunner 965" sits directly beneath the title. The detailed charts are headed "Data: Garmin Forerunner 965". The attribution is visible text, not a tooltip. |
| `03-analytics-desktop.png` | Analytics: totals, weekly volume, training load, pace trend | Combined or derived data: "Data partly obtained from Garmin devices" appears under the summary tiles, in the header of the analytics area and under the training-load figures. Garmin is named as a contributing source, with no implied endorsement of other data. |
| `04-plan-desktop.png` | Training plan with completion marks | Derived data: plan completion is computed from runs that include Garmin runs, so the plan carries the same note in its header. |
| `05-ai-coach-reply-desktop.png` | AI coach reply about a Garmin run | AI use of Garmin data: a reply whose input included Garmin data is labelled "This answer takes into account data from Garmin devices". Garmin data is sent to the AI model only with the athlete's separate opt-in consent. |
| `06-garmin-connect-connected.png` | Profile, Garmin Connect block (connected) | Authenticating applications: full app name "Garmin Connect" and the official app tile. The tile is unaltered and shown at 88 px. |
| `07-garmin-connect-not-connected.png` | Profile, Garmin Connect block (not connected) | Same rules. The call to action reads "Connect Garmin Connect". |
| `08-coach-view-desktop.png` | Coach viewing an athlete (plan, weekly volume, load, run log) | Multi-entry displays: each Garmin run has per-entry attribution, and the derived plan, chart and load views carry the note in their header or footer. |
| `09-today-mobile.png` | Mobile home screen ("Today") | Recent runs show per-entry attribution. One note covers the screen's derived figures (day plan, load, totals). |
| `10-run-log-mobile.png` | Mobile run log | As in 01. |
| `11-run-details-mobile.png` | Mobile run details | As in 02. |

## Not applicable

- **Exports and sharing:** the app has no export or social sharing of run
  data. The only export is a training plan template (CSV/JSON) with no
  activity data. If one is added later, it will carry the attribution, and
  we will notify Garmin in advance.
- **Third parties:** Garmin data is not passed to other systems, except the AI
  model provider (Anthropic or OpenAI), and only with the athlete's opt-in.
  The provider's output is shown only to that athlete and is labelled as
  above.
