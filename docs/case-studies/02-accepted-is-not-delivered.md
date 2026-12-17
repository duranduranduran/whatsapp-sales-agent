# Accepted is not delivered

*Template messages that "succeeded" and never arrived, and what a message ID actually measures.*

## Symptom

Customers weren't receiving some WhatsApp template messages (order updates and reminders with an image header). Our logs said everything was fine: the send call returned a success response with a message ID every time. The only signal was people asking "did you send it?" in chats where we had a message ID.

## Wrong first idea

Because the API returned a message ID, I assumed the message had been delivered and looked elsewhere: template approval status, the customer's phone, the 24-hour messaging window, rate limits. All plausible, all fine.

## Evidence

The turning point was treating the message ID as what it is: proof that the platform **accepted** the request, not that the message reached the phone. Delivery is reported later and separately, through status webhooks (`sent`, `delivered`, `read`, or `failed` with an error code). We weren't storing those statuses next to the message, so the failures were invisible.

Once I joined the statuses to the sends, the failed messages had something in common: they all used an image header, and the image URLs pointed to files in the app's local upload folder. That folder was wiped on every redeploy. The send was accepted with a URL that later returned an error when the platform went to fetch the media, so the message failed after we had already logged it as a success.

## Fix

- Media for templates moved to durable storage, so header URLs survive deploys.
- Delivery statuses are stored per message and shown where the team works, so "accepted but failed" is visible instead of silent.
- The internal definition of "sent" changed: a message counts as delivered only when a `delivered` (or `read`) status arrives, not when the API returns an ID.

## Tradeoff

Tracking delivery means another webhook to handle, another table and more state per message, and alerting that needs care so it doesn't cry wolf about normal delays. It is more moving parts for something that "already worked". But a success metric that measures the wrong thing is worse than no metric, because it actively hides failures.

The general lesson I took from it: for every external call, know whether the response means *accepted* or *done*, and measure the one you actually care about.
