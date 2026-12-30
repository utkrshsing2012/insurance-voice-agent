"""Plain sentences for each Say. The AI layer will make these sound natural."""
from .call import Say

LINES = {
    "introduce": "Hello, I'm an AI assistant calling for Example Life Insurance. Am I speaking with {name}, and is now a good time?",
    "ask_better_time": "No problem. When would be a better time to call?",
    "ask_better_time_for_customer": "This is a personal call, so I can only discuss it with {name}. When would be a good time to reach them?",
    "ask_date_of_birth": "Before I continue, please tell me your full date of birth.",
    "ask_date_of_birth_again": "That doesn't match our records. Could you say your full date of birth once more?",
    "cannot_discuss_yet": "I can only share details with {name}. Am I speaking with {name}?",
    "need_birth_date_first": "I can only share details after I've confirmed who I'm speaking with. Please tell me your full date of birth.",
    "use_official_number": "I couldn't confirm your identity, so I can't share anything on this call. Please contact Example Life Insurance on its official number. Goodbye.",
    "explain": "Thank you. Your premium of ₹{amount_rupees:,} was due on {due_date:%-d %B}. The last date to pay is {last_date:%-d %B}. Is that clear?",
    "explain_simply": "You have ₹{amount_rupees:,} to pay by {last_date:%-d %B}. It was due on {due_date:%-d %B}. Is that clear?",
    "repeat_details": "It's ₹{amount_rupees:,}, which was due on {due_date:%-d %B}. The last date to pay is {last_date:%-d %B}. How would you like to go ahead?",
    "ask_why": "May I ask what stopped the payment from going through?",
    "ask_why_first": "Understood. First, may I ask what stopped the payment from going through?",
    "ask_why_again": "Was it something like a failed payment, a difficult month, or something else?",
    "offer_options": "You can pay now with a link, choose a date up to {last_date:%-d %B}, or have a person call you. Which would you like?",
    "ask_future_date": "That date has already passed. Which coming date would work?",
    "date_too_late": "The last date to pay is {last_date:%-d %B}, and the policy could lapse after that. Could you pay by then?",
    "offer_person": "Would you like a person to call you about this?",
    "confirm_link": "I'll send you a payment link now. Shall I go ahead?",
    "confirm_date": "So you'll pay by {pay_by:%-d %B}. Is that right?",
    "link_sent_ask_received": "I've sent the link. Has it arrived?",
    "thank_for_promise": "Thank you. I've noted that you'll pay by {pay_by:%-d %B}. Goodbye.",
    "ask_payment_details": "Thank you. Our record doesn't show it yet. When and how did you pay?",
    "handover": "I'll pass this to a person, who will call you. You won't get more automated calls about this. Goodbye.",
    "condolences_handover": "I'm very sorry for your loss. I'll ask a person to contact you, and the automated calls will stop. Goodbye.",
    "confirm_no_more_calls": "Understood. We won't call you again. Goodbye.",
    "thank_and_end": "Thank you for your time. Goodbye.",
}


# Based on the regulator's consumer site: https://policyholder.gov.in/web/guest/life3
APPROVED_ANSWERS = {
    "what_is_a_lapse": "If the premium isn't paid before the grace period ends, the policy is treated as "
                       "discontinued. What happens to your cover and benefits then depends on your policy's "
                       "terms. Shall we look at how you could pay?",
}


def to_text(say: Say) -> str:
    if say.intent == "approved_answer":
        return APPROVED_ANSWERS[say.facts["topic"]]
    return LINES[say.intent].format(**say.facts)
