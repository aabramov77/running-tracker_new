# Email to Garmin — Telegram bot (#43)

- **To:** connect-support@developer.garmin.com
- **Subject:** Running Tracker — advance notice: AI coach replies with Garmin data in a Telegram bot (Activity API)
- **Attachments:** Telegram screenshots (3 PNG): a reply with the Garmin
  data line, `/last` on a Garmin run, the «Telegram» block in the profile

Before sending:
- release the Garmin device attribution in `/last` to production (done on dev
  2026-12-21, change `garmin-attribution-coach-runs`);
- screenshots: from dev with `TELEGRAM_GARMIN_DEV=on` (the bot there is
  operator-only); if they show a different watch model, change the example
  in the text;
- fill in the Client ID when sending: the same as in the previous notice; it
  is not kept in the public repository.

`TELEGRAM_GARMIN_PROD=on` — no earlier than 30 days after sending
(agreement §6.6). Previous notice (web app, 2026-12-15): [`email.md`](email.md).

---

Hello Garmin Connect Developer Program team,

This is an advance notice under section 6.6 of the program agreement for
Running Tracker (Activity API, Starter partner, Client ID: <your Garmin client ID>).
On 2026-12-15 I notified you about the web app interfaces that show Garmin
data. This notice covers one new interface: a Telegram bot for our AI coach.

What the bot does
- An athlete links their Running Tracker account to their own Telegram
  account from the profile page, using a one-time link. They can unlink at
  any time from the profile page or with the /unlink command.
- The bot works only in a private chat with the linked athlete. It answers
  training questions with the same AI coach and the same rules as the web
  app. It does not post to groups or channels and does not send unsolicited
  messages.

How Garmin data is involved
- Garmin data reaches the AI model only with the athlete's separate opt-in
  consent, as on the web app. The bot sends no raw Garmin data to Telegram:
  no FIT files, tracks or data streams. The chat receives only the AI coach's
  text reply, which may mention figures from the athlete's own runs.
- Every reply whose input included Garmin data ends with the line
  "This answer takes into account data from Garmin devices" (Russian UI:
  "Ответ учитывает данные с устройств Garmin").
- When the athlete asks the bot to analyse a Garmin-sourced run, the bot
  names the run with its device attribution, for example "Analysing run:
  Long run 14.2 km · 2026-12-14 · Garmin Forerunner 965".

Third party
Telegram is the delivery channel. Replies sent to the athlete's own chat are
stored by Telegram and remain there after the athlete unlinks the bot or
deletes their Garmin data in our app. The athlete can delete these messages
in Telegram. Our privacy policy discloses this. Previously we told you that
Garmin data goes to no third party other than the AI model provider. With
this feature, Telegram also receives AI replies that may include Garmin-derived
information, and only for athletes who link the bot themselves.

Until the notice period ends, the bot is live only for the operator's account.
Garmin data is switched off in the production bot; it is enabled only on our
test instance, for the operator's own data. We plan to enable Garmin data in
the production bot no earlier than 30 days from this notice. Screenshots from
the test instance are attached.
Please let us know if anything should be changed.

Best regards,
Alexander Abramov
Running Tracker
abgussoft@gmail.com
