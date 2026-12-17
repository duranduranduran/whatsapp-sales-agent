# The fix that would have silenced real payments

*A product photo read as a payment receipt, and why the obvious gate was the wrong fix.*

## Symptom

A customer sent a photo of a product to ask whether it came in another color. The agent replied as if a payment had arrived, and the team got a "new payment to review" notification for a picture of a phone case. It was embarrassing in the chat and noisy for the team.

## Wrong first idea

The obvious fix was a gate: **no order, no payment notification.** If a conversation had no open order, an incoming image couldn't be a payment, so don't notify anyone and don't treat it as one. It was a one-line condition, easy to test, and it would have closed the exact case in front of me.

## Evidence

Before shipping it, I checked the gate against real past conversations instead of the one bad example. I pulled the images that *had* turned out to be genuine payments and asked how many arrived in conversations with no open order. It wasn't a rounding error. Customers pay in installments, send a deposit before deciding on the final item, or pay a balance on an order a person created by hand outside the bot. In all of those the receipt arrives with no order attached.

The gate would have fixed the false positive by quietly dropping real money. Worse, it would have failed silently: nobody gets an alert for a notification that was never sent.

## Fix

I split the problem in two, because it was two problems:

1. **What the bot says.** The model must never tell a customer a payment is confirmed. That is enforced in code: an output guard checks every reply, and if one claims a payment was received or confirmed while the order isn't staff-verified, it is replaced with a neutral "I've passed this to the team" message. The real confirmation text is written by code, and only after a staff member verifies.
2. **Who looks at images.** Every image goes to the staff review queue, order or no order. The prompt tells the model it can't see the image and that it might be a product photo or a receipt.

The false confirmation went away, and no real payment depends on the bot guessing what's in a picture.

## Tradeoff

Staff review more images, including product photos that obviously aren't payments. That's a deliberate trade: a few seconds of human attention on a harmless photo is cheap, and a payment that silently never reaches anyone is expensive and invisible. A classifier that pre-sorts images is a reasonable next step, but as a way to prioritize the queue, not as a gate that can drop things.

In this repo: `check_reply` in [`app/guards.py`](../../app/guards.py), `handle_image` in [`app/agent.py`](../../app/agent.py), and eval cases `13_photo_is_not_payment`, `15_payment_claim_es` and `16_receipt_without_order`.
