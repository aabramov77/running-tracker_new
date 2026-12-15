# Email to Garmin

- **To:** connect-support@developer.garmin.com
- **Subject:** Running Tracker — advance notice of UI with Garmin attribution (Activity API)
- **Attachments:** the 11 PNG files from this folder and `README.md` (or its text pasted below the message)

---

Hello Garmin Connect Developer Program team,

Running Tracker is a web app for runners (training plan, run log, training
load, AI coach). It is integrated with the Activity API as a Starter partner.
Client ID: <your Garmin client ID>.

As required by the program agreement, I am giving at least 30 days' notice
before releasing these user interfaces to all users. They show Garmin
device-sourced data and the Garmin Connect brand. The integration is
currently live only for the operator's own account.

The attached mockups come from a test instance with synthetic data. They
cover every place where the app displays Garmin data or Garmin brand
features:
- the run log;
- run details with charts;
- analytics and training load;
- the training plan;
- AI coach replies;
- the Garmin Connect connection block;
- the coach view;
- the mobile layouts.

The attached README maps each screen to the API Brand Guidelines. In short:
- "Garmin [device model]" appears next to each Garmin run and beneath the
  title of its details. The model comes from `deviceName`; when it is
  unknown, the label is "Garmin".
- Summaries, charts, plan views and training load that include Garmin data
  carry the note "Data partly obtained from Garmin devices".
- AI coach replies that used Garmin data are labelled as such. Garmin data
  reaches the AI model only with the user's separate opt-in consent.
- The connection uses the full name "Garmin Connect" and the unaltered
  official app tile at 88 px.

We plan to make the integration available to all users no earlier than 30
days from this notice. Please let us know if anything should be changed.

Best regards,
<your name>
Running Tracker
abgussoft@gmail.com
