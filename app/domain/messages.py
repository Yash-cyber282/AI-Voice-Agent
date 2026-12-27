"""Customer-facing reply texts in English, Hindi and Hinglish.

Every string the simulated agent says to a customer comes from this file so
that a reviewer can read the whole script in one place. ``t(key, lang, **kw)``
formats the text for the customer's configured language.
"""

from __future__ import annotations

from app.domain.schemas import SLOT_CODES, SLOT_LABELS, SLOT_LABELS_HI

_APPLIANCE_LABELS: dict[str, dict[str, str]] = {
    "washing_machine": {"en": "washing machine", "hi": "वॉशिंग मशीन", "hinglish": "washing machine"},
    "refrigerator": {"en": "fridge", "hi": "फ्रिज", "hinglish": "fridge"},
    "air_conditioner": {"en": "AC", "hi": "एसी", "hinglish": "AC"},
    "microwave_oven": {"en": "microwave oven", "hi": "माइक्रोवेव ओवन", "hinglish": "microwave"},
    "water_heater": {"en": "geyser", "hi": "गीज़र", "hinglish": "geyser"},
    "ceiling_fan": {"en": "ceiling fan", "hi": "पंखा", "hinglish": "ceiling fan"},
    "dishwasher": {"en": "dishwasher", "hi": "डिशवॉशर", "hinglish": "dishwasher"},
    "air_cooler": {"en": "air cooler", "hi": "कूलर", "hinglish": "cooler"},
}

_LANG_ALIASES = {"en": "en", "hi": "hi", "hinglish": "hinglish"}


def _lang(lang: str | None) -> str:
    return _LANG_ALIASES.get((lang or "en").lower(), "en")


def appliance_label(appliance: str | None, lang: str | None = "en") -> str:
    key = (appliance or "appliance").strip().lower()
    labels = _APPLIANCE_LABELS.get(key)
    if labels:
        return labels[_lang(lang)]
    return key.replace("_", " ")


def slot_label(slot: str | None, lang: str | None = "en") -> str:
    if not slot:
        return ""
    if _lang(lang) == "hi":
        return SLOT_LABELS_HI.get(slot, slot)
    return SLOT_LABELS.get(slot, slot)


def slot_list(lang: str | None = "en") -> str:
    if _lang(lang) == "hi":
        return ", ".join(SLOT_LABELS_HI[s] for s in SLOT_CODES)
    return "10 am to 12 pm, 12 pm to 2 pm, 2 pm to 4 pm, or 4 pm to 6 pm"


# ---------------------------------------------------------------------------
# Message catalogue
# ---------------------------------------------------------------------------

MESSAGES: dict[str, dict[str, str]] = {
    # -- menu ---------------------------------------------------------------
    "greeting_menu": {
        "en": (
            "Hello, this is Shramii home repair service. Your {appliance} visit is booked "
            "for tomorrow, {slot}. Press 1 to confirm, 2 to cancel, or 3 to reschedule. "
            "You can also speak your answer."
        ),
        "hi": (
            "नमस्ते, यह श्रमी हाउस रिपेयर सर्विस है। आपकी {appliance} विज़िट कल {slot} के लिए "
            "बुक है। कन्फर्म करने के लिए 1 दबाएँ, रद्द करने के लिए 2, और समय बदलने के लिए 3 "
            "दबाएँ। आप बोलकर भी जवाब दे सकते हैं।"
        ),
        "hinglish": (
            "Namaste, ye Shramii home repair service hai. Aapki {appliance} visit kal {slot} "
            "ke liye book hai. Confirm karne ke liye 1 dabayein, cancel ke liye 2, aur "
            "reschedule ke liye 3 dabayein. Aap bolkar bhi jawab de sakte hain."
        ),
    },
    "greeting_menu_retry": {
        "en": (
            "Hello again, this is Shramii home repair service. We could not reach you a moment "
            "ago, so we are trying once more about your {appliance} visit tomorrow, {slot}. "
            "Press 1 to confirm, 2 to cancel, or 3 to reschedule."
        ),
        "hi": (
            "नमस्ते, यह श्रमी हाउस रिपेयर सर्विस है। अभी आपसे संपर्क नहीं हो पाया था, इसलिए हम "
            "एक बार फिर कॉल कर रहे हैं। आपकी {appliance} विज़िट कल {slot} के लिए बुक है। "
            "कन्फर्म के लिए 1, रद्द करने के लिए 2, समय बदलने के लिए 3 दबाएँ।"
        ),
        "hinglish": (
            "Namaste, ye Shramii home repair service hai. Abhi aapka phone nahi utha tha, "
            "isliye hum ek baar phir call kar rahe hain. Aapki {appliance} visit kal {slot} "
            "ke liye book hai. Confirm ke liye 1, cancel ke liye 2, reschedule ke liye 3 "
            "dabayein."
        ),
    },
    "greeting_offer": {
        "en": (
            "Hello, this is Shramii home repair service. A slot has opened up for your "
            "{appliance} tomorrow, {slot}. Press 1 to confirm this slot, 2 if you do not "
            "want it, or 3 if you need a different time."
        ),
        "hi": (
            "नमस्ते, यह श्रमी हाउस रिपेयर सर्विस है। आपकी {appliance} के लिए कल {slot} का "
            "स्लॉट खाली हुआ है। यह स्लॉट कन्फर्म करने के लिए 1 दबाएँ, नहीं चाहिए तो 2, और "
            "कोई और समय चाहिए तो 3 दबाएँ।"
        ),
        "hinglish": (
            "Namaste, ye Shramii home repair service hai. Aapki {appliance} ke liye kal "
            "{slot} ka slot khali hua hai. Ye slot confirm karne ke liye 1 dabayein, nahi "
            "chahiye to 2, aur koi aur time chahiye to 3 dabayein."
        ),
    },
    "greeting_offer_retry": {
        "en": (
            "Hello again, this is Shramii home repair service. We could not reach you a moment "
            "ago, so we are trying once more. A slot has opened up for your {appliance} "
            "tomorrow, {slot}. Press 1 to confirm this slot, 2 if you do not want it, or 3 "
            "if you need a different time."
        ),
        "hi": (
            "नमस्ते, यह श्रमी हाउस रिपेयर सर्विस है। अभी संपर्क नहीं हो पाया था, इसलिए हम एक "
            "बार फिर कॉल कर रहे हैं। आपकी {appliance} के लिए कल {slot} का स्लॉट खाली हुआ है। "
            "कन्फर्म के लिए 1, नहीं चाहिए तो 2, और कोई और समय चाहिए तो 3 दबाएँ।"
        ),
        "hinglish": (
            "Namaste, ye Shramii home repair service hai. Abhi aapka phone nahi utha tha, "
            "isliye hum ek baar phir call kar rahe hain. Aapki {appliance} ke liye kal {slot} "
            "ka slot khali hua hai. Confirm ke liye 1, nahi chahiye to 2, aur koi aur time "
            "chahiye to 3 dabayein."
        ),
    },
    "menu_repeat": {
        "en": "Please press 1 to confirm, 2 to cancel, or 3 to reschedule.",
        "hi": "कृपया कन्फर्म करने के लिए 1, रद्द करने के लिए 2, या समय बदलने के लिए 3 दबाएँ।",
        "hinglish": "Please 1 dabayein confirm ke liye, 2 cancel ke liye, ya 3 reschedule ke liye.",
    },
    "offer_menu_repeat": {
        "en": "Please press 1 to confirm this slot, 2 if you do not want it, or 3 for a different time.",
        "hi": "कृपया यह स्लॉट कन्फर्म करने के लिए 1, नहीं चाहिए तो 2, या दूसरा समय चाहिए तो 3 दबाएँ।",
        "hinglish": "Please 1 dabayein ye slot confirm karne ke liye, 2 agar nahi chahiye, "
        "ya 3 dusre time ke liye.",
    },
    "invalid_key": {
        "en": "{key} is not a valid key.",
        "hi": "{key} मान्य कुंजी नहीं है।",
        "hinglish": "{key} valid key nahi hai.",
    },
    "menu_not_understood": {
        "en": "Sorry, I did not understand that.",
        "hi": "माफ़ कीजिए, मैं समझ नहीं पाया।",
        "hinglish": "Sorry, main samajh nahi paaya.",
    },
    # -- detail questions ---------------------------------------------------
    "ask_problem": {
        "en": "In a few words, what is the problem with your {appliance}?",
        "hi": "कृपया कुछ शब्दों में बताइए, आपकी {appliance} में क्या समस्या है?",
        "hinglish": "Thode shabdon mein bataiye, aapki {appliance} mein kya problem hai?",
    },
    "ask_problem_again": {
        "en": "Sorry, I did not catch that. What is the problem with your {appliance}?",
        "hi": "माफ़ कीजिए, मैं समझ नहीं पाया। आपकी {appliance} में क्या समस्या है?",
        "hinglish": "Sorry, main samajh nahi paaya. Aapki {appliance} mein kya problem hai?",
    },
    "ask_landmark": {
        "en": "Which landmark is near your home?",
        "hi": "आपका घर किस लैंडमार्क के पास है?",
        "hinglish": "Aapka ghar kis landmark ke paas hai?",
    },
    "ask_landmark_again": {
        "en": "Sorry, I did not catch that. Which landmark is near your home?",
        "hi": "माफ़ कीजिए, मैं समझ नहीं पाया। आपका घर किस लैंडमार्क के पास है?",
        "hinglish": "Sorry, main samajh nahi paaya. Aapka ghar kis landmark ke paas hai?",
    },
    "confirm_slot_q": {
        "en": (
            "Your visit is for tomorrow, {slot}. Is that time still fine? "
            "Press 1 if it is fine, or 2 to change the time."
        ),
        "hi": (
            "आपकी विज़िट कल {slot} के लिए है। क्या वह समय ठीक है? ठीक है तो 1 दबाएँ, "
            "समय बदलना है तो 2 दबाएँ।"
        ),
        "hinglish": (
            "Aapki visit kal {slot} ke liye hai. Kya wo time theek hai? Theek hai to 1 "
            "dabayein, time change karna hai to 2 dabayein."
        ),
    },
    "confirm_slot_same_q": {
        "en": (
            "Your visit is already reserved for tomorrow, {slot}. Is that time fine? "
            "Press 1 if it is fine, or 2 to change the time."
        ),
        "hi": (
            "आपकी विज़िट पहले से कल {slot} के लिए रिज़र्व है। क्या वह समय ठीक है? "
            "ठीक है तो 1 दबाएँ, समय बदलना है तो 2 दबाएँ।"
        ),
        "hinglish": (
            "Aapki visit pehle se kal {slot} ke liye reserved hai. Kya wo time theek hai? "
            "Theek hai to 1 dabayein, time change karna hai to 2 dabayein."
        ),
    },
    "confirm_slot_again": {
        "en": "Sorry, is tomorrow {slot} still fine? Press 1 for yes, or 2 to change the time.",
        "hi": "माफ़ कीजिए, क्या कल {slot} ठीक है? हाँ के लिए 1 दबाएँ, या समय बदलने के लिए 2 दबाएँ।",
        "hinglish": "Sorry, kya kal {slot} theek hai? Haan ke liye 1 dabayein, ya time change "
        "karne ke liye 2 dabayein.",
    },
    "ask_preferred_slot": {
        "en": "Which time slot would you prefer tomorrow? We have {slots}.",
        "hi": "आप कल कौन सा समय पसंद करेंगे? हमारे पास {slots} हैं।",
        "hinglish": "Aap kal kaunsa time slot prefer karenge? Hamare paas {slots} hain.",
    },
    "ask_preferred_slot_again": {
        "en": "Sorry, which time slot would you prefer tomorrow? We have {slots}.",
        "hi": "माफ़ कीजिए, आप कल कौन सा समय पसंद करेंगे? हमारे पास {slots} हैं।",
        "hinglish": "Sorry, aap kal kaunsa time slot prefer karenge? Hamare paas {slots} hain.",
    },
    # -- slot offers ----------------------------------------------------------
    "slot_offer_open": {
        "en": "Slot {slot} is open. Shall I book it for you? Press 1 for yes, or 2 for no.",
        "hi": "{slot} का स्लॉट खाली है। क्या मैं यह बुक कर दूँ? हाँ के लिए 1 दबाएँ, ना के लिए 2।",
        "hinglish": "{slot} ka slot khali hai. Kya main ye book kar doon? Haan ke liye 1 "
        "dabayein, na ke liye 2.",
    },
    "slot_offer_tentative": {
        "en": (
            "I can offer you tomorrow, {slot}. Shall I book that slot? "
            "Press 1 for yes, or 2 for no."
        ),
        "hi": "मैं आपको कल {slot} का स्लॉट दे सकता हूँ। क्या मैं यह बुक कर दूँ? हाँ के लिए 1, ना के लिए 2।",
        "hinglish": "Main aapko kal {slot} ka slot de sakta hoon. Kya main ye book kar doon? "
        "Haan ke liye 1, na ke liye 2.",
    },
    "slot_offer_alternative": {
        "en": (
            "Sorry, {wanted} is full tomorrow. I can offer {offered} instead, or we can look "
            "for another date. Press 1 to book {offered}, or 2 for no."
        ),
        "hi": (
            "माफ़ कीजिए, कल {wanted} का स्लॉट भरा हुआ है। हम {offered} दे सकते हैं, या कोई "
            "दूसरी तारीख देख सकते हैं। {offered} बुक करने के लिए 1 दबाएँ, ना के लिए 2।"
        ),
        "hinglish": (
            "Sorry, kal {wanted} full hai. Hum {offered} de sakte hain, ya koi dusri date "
            "dekh sakte hain. {offered} book karne ke liye 1 dabayein, na ke liye 2."
        ),
    },
    "slot_offer_alternative_tentative": {
        "en": (
            "Sorry, {wanted} is full tomorrow. I can offer {offered} instead, or we can look "
            "for another date. Shall I book {offered}? Press 1 for yes, or 2 for no."
        ),
        "hi": (
            "माफ़ कीजिए, कल {wanted} का स्लॉट भरा हुआ है। हम {offered} दे सकते हैं, या कोई "
            "दूसरी तारीख देख सकते हैं। क्या मैं {offered} बुक कर दूँ? हाँ के लिए 1, ना के लिए 2।"
        ),
        "hinglish": (
            "Sorry, kal {wanted} full hai. Hum {offered} de sakte hain, ya koi dusri date "
            "dekh sakte hain. Kya main {offered} book kar doon? Haan ke liye 1, na ke liye 2."
        ),
    },
    # -- contradiction --------------------------------------------------------
    "contradiction_q": {
        "en": (
            "You confirmed your visit just now, but you say you will not be home. Would you "
            "like to cancel the visit or reschedule it? Press 1 to cancel, 2 to reschedule, "
            "or simply tell me."
        ),
        "hi": (
            "आपने अभी अपनी विज़िट कन्फर्म की, लेकिन आप कह रहे हैं कि आप घर पर नहीं होंगे। क्या आप "
            "विज़िट रद्द करना चाहते हैं या समय बदलना चाहते हैं? रद्द करने के लिए 1, समय बदलने के "
            "लिए 2 दबाएँ, या बोलकर बताइए।"
        ),
        "hinglish": (
            "Aapne abhi visit confirm ki, lekin aap keh rahe hain ki aap ghar par nahi honge. "
            "Kya aap visit cancel karna chahte hain ya reschedule? Cancel ke liye 1, "
            "reschedule ke liye 2 dabayein, ya bolkar bataiye."
        ),
    },
    # -- acknowledgements and endings -----------------------------------------
    "confirmed_pressed": {
        "en": "Thank you, your visit for tomorrow, {slot}, is confirmed.",
        "hi": "धन्यवाद, कल {slot} की आपकी विज़िट कन्फर्म हो गई है।",
        "hinglish": "Thank you, kal {slot} ki aapki visit confirm ho gayi hai.",
    },
    "booked_offer": {
        "en": "Thank you, your visit is confirmed for tomorrow, {slot}.",
        "hi": "धन्यवाद, कल {slot} के लिए आपकी विज़िट कन्फर्म हो गई है।",
        "hinglish": "Thank you, kal {slot} ke liye aapki visit confirm ho gayi hai.",
    },
    "booked_reschedule": {
        "en": "Done, your visit has been moved to tomorrow, {slot}.",
        "hi": "हो गया, आपकी विज़िट कल {slot} पर शिफ़्ट कर दी गई है।",
        "hinglish": "Ho gaya, aapki visit kal {slot} par shift kar di gayi hai.",
    },
    "cancelled": {
        "en": "Your visit for tomorrow has been cancelled. Thank you for letting us know.",
        "hi": "कल की आपकी विज़िट रद्द कर दी गई है। हमें बताने के लिए धन्यवाद।",
        "hinglish": "Kal ki aapki visit cancel kar di gayi hai. Batane ke liye thank you.",
    },
    "declined_offer": {
        "en": "Thank you for letting us know. We have closed this waiting-list offer for you.",
        "hi": "बताने के लिए धन्यवाद। हमने आपके लिए यह वेटिंग-लिस्ट ऑफ़र बंद कर दिया है।",
        "hinglish": "Batane ke liye thank you. Humne aapke liye ye waiting-list offer band kar diya hai.",
    },
    "declined_different_time": {
        "en": (
            "Thank you. I have noted that this time does not suit you and passed it to our "
            "team. They will call you if another slot opens up."
        ),
        "hi": (
            "धन्यवाद। मैंने नोट कर लिया है कि यह समय आपको ठीक नहीं लगा और यह हमारी टीम को भेज "
            "दिया है। कोई और स्लॉट खाली होने पर वे आपको कॉल करेंगे।"
        ),
        "hinglish": (
            "Thank you. Main note kar raha hoon ki ye time aapko suit nahi karta, aur ye "
            "hamari team ko bhej diya hai. Koi aur slot khali hua to wo aapko call karenge."
        ),
    },
    "preference_saved_slot": {
        "en": (
            "Okay, I have noted that you prefer {slot}. It is full right now, so our team "
            "will get back to you to confirm another slot or another date. Thank you."
        ),
        "hi": (
            "ठीक है, मैंने नोट किया कि आप {slot} पसंद करते हैं। अभी वह भरा हुआ है, इसलिए हमारी "
            "टीम दूसरा स्लॉट या दूसरी तारीख तय करने के लिए आपसे संपर्क करेगी। धन्यवाद।"
        ),
        "hinglish": (
            "Theek hai, maine note kiya ki aap {slot} prefer karte hain. Abhi wo full hai, "
            "isliye hamari team dusra slot ya dusri date confirm karne ke liye aapse contact "
            "karegi. Thank you."
        ),
    },
    "preference_saved_any": {
        "en": (
            "Okay, I have noted that you need a different time. Our team will call you to "
            "arrange another slot or date. Thank you."
        ),
        "hi": (
            "ठीक है, मैंने नोट किया कि आपको कोई और समय चाहिए। हमारी टीम दूसरा स्लॉट या तारीख तय "
            "करने के लिए आपको कॉल करेगी। धन्यवाद।"
        ),
        "hinglish": (
            "Theek hai, maine note kiya ki aapko koi aur time chahiye. Hamari team dusra slot "
            "ya date arrange karne ke liye aapko call karegi. Thank you."
        ),
    },
    "complete": {
        "en": (
            "Thank you. Your visit is confirmed for tomorrow, {slot}. Our technician will "
            "come with your details. Goodbye."
        ),
        "hi": (
            "धन्यवाद। आपकी विज़िट कल {slot} के लिए कन्फर्म है। हमारे तकनीशियन आपके दिए विवरण "
            "के साथ आएँगे। नमस्ते।"
        ),
        "hinglish": (
            "Thank you. Aapki visit kal {slot} ke liye confirm hai. Hamare technician aapki "
            "details ke saath aayenge. Goodbye."
        ),
    },
    "complete_with_handoff": {
        "en": (
            "Thank you. Your visit stays confirmed for tomorrow, {slot}. Our team will call "
            "you back about the remaining details. Goodbye."
        ),
        "hi": (
            "धन्यवाद। आपकी विज़िट कल {slot} के लिए कन्फर्म रहेगी। बाकी जानकारी के लिए हमारी टीम "
            "आपको वापस कॉल करेगी। नमस्ते।"
        ),
        "hinglish": (
            "Thank you. Aapki visit kal {slot} ke liye confirmed rahegi. Baaki details ke "
            "liye hamari team aapko wapas call karegi. Goodbye."
        ),
    },
    "hold_unclear": {
        "en": (
            "I am sorry, I could not understand that clearly. I have kept your visit on hold "
            "and asked a person from our team to call you back. Thank you."
        ),
        "hi": (
            "माफ़ कीजिए, मैं यह स्पष्ट रूप से समझ नहीं पाया। मैंने आपकी विज़िट होल्ड पर रखी है और "
            "हमारी टीम के एक व्यक्ति से आपको वापस कॉल करने के लिए कहा है। धन्यवाद।"
        ),
        "hinglish": (
            "Sorry, main ye saaf-saaf samajh nahi paaya. Maine aapki visit hold par rakhi hai "
            "aur hamari team ke ek person se aapko wapas call karne ke liye kaha hai. Thank you."
        ),
    },
    "urgent_safety": {
        "en": (
            "Please switch off the appliance and unplug it if it is safe to do so. Stop using "
            "it right away. If you see smoke or fire, call 112 immediately. I am alerting a "
            "person from our team right now."
        ),
        "hi": (
            "कृपया अगर सुरक्षित हो तो उपकरण बंद करें और प्लग निकाल दें। इसका इस्तेमाल तुरंत बंद "
            "कर दें। अगर धुआँ या आग दिखे तो तुरंत 112 पर कॉल करें। मैं अभी हमारी टीम के एक "
            "व्यक्ति को सूचित कर रहा हूँ।"
        ),
        "hinglish": (
            "Please agar safe ho to appliance band karke plug nikal dijiye. Iska use turant "
            "band kar dijiye. Agar dhuan ya aag dikhe to turant 112 par call kijiye. Main "
            "abhi hamari team ke ek person ko alert kar raha hoon."
        ),
    },
    "opt_out": {
        "en": (
            "I am sorry for the disturbance. I have marked your number as do-not-call, so you "
            "will not get automated calls from us again. A person from our team will follow "
            "up about tomorrow's visit."
        ),
        "hi": (
            "परेशान करने के लिए माफ़ कीजिए। मैंने आपका नंबर डू-नॉट-कॉल के रूप में दर्ज कर दिया है, "
            "इसलिए अब आपको हमारी ओर से ऑटोमेटेड कॉल नहीं आएगी। कल की विज़िट के बारे में हमारी टीम "
            "का एक व्यक्ति आपसे संपर्क करेगा।"
        ),
        "hinglish": (
            "Pareshan karne ke liye sorry. Maine aapka number do-not-call mark kar diya hai, "
            "isliye ab aapko hamari taraf se automated call nahi aayegi. Kal ki visit ke baare "
            "mein hamari team ka ek person aapse contact karega."
        ),
    },
    "model_unavailable": {
        "en": (
            "Sorry, I am having trouble understanding right now. I have passed your case to a "
            "person from our team who will call you back. Goodbye."
        ),
        "hi": (
            "माफ़ कीजिए, मुझे अभी समझने में परेशानी हो रही है। मैंने आपका मामला हमारी टीम के एक "
            "व्यक्ति को भेज दिया है, वह आपको वापस कॉल करेंगे। नमस्ते।"
        ),
        "hinglish": (
            "Sorry, mujhe abhi samajhne mein dikkat ho rahi hai. Maine aapka case hamari team "
            "ke ek person ko bhej diya hai, wo aapko wapas call karenge. Goodbye."
        ),
    },
    "faq_not_found": {
        "en": (
            "I am sorry, I do not have that information in my list, so I will not guess. I "
            "have passed your question to a person from our team who will call you back."
        ),
        "hi": (
            "माफ़ कीजिए, यह जानकारी मेरी सूची में नहीं है, इसलिए मैं अंदाज़ा नहीं लगाऊँगा। मैंने "
            "आपका सवाल हमारी टीम के एक व्यक्ति को भेज दिया है, वह आपको वापस कॉल करेंगे।"
        ),
        "hinglish": (
            "Sorry, ye jaankari meri list mein nahi hai, isliye main guess nahi karunga. "
            "Maine aapka sawal hamari team ke ek person ko bhej diya hai, wo aapko wapas call karenge."
        ),
    },
    "faq_cost": {
        "en": (
            "I am sorry, I cannot give you a repair estimate. The technician will check the "
            "appliance and give you a written estimate before any work. I have passed this to "
            "a person from our team to call you back about the cost."
        ),
        "hi": (
            "माफ़ कीजिए, मैं मरम्मत का अनुमान नहीं बता सकता। तकनीशियन उपकरण देखकर, काम शुरू करने "
            "से पहले लिखित अनुमान देंगे। मैंने यह बात हमारी टीम के एक व्यक्ति को भेज दी है, वह "
            "लागत के बारे में आपको वापस कॉल करेंगे।"
        ),
        "hinglish": (
            "Sorry, main repair ka estimate nahi de sakta. Technician appliance check karke, "
            "kaam shuru karne se pehle likhit estimate denge. Maine ye hamari team ke ek person "
            "ko bhej diya hai, wo cost ke baare mein aapko wapas call karenge."
        ),
    },
    "faq_model_failed": {
        "en": (
            "I am sorry, I could not check that information right now. I have passed your "
            "question to a person from our team who will call you back."
        ),
        "hi": (
            "माफ़ कीजिए, मैं अभी यह जानकारी नहीं देख सका। मैंने आपका सवाल हमारी टीम के एक "
            "व्यक्ति को भेज दिया है, वह आपको वापस कॉल करेंगे।"
        ),
        "hinglish": (
            "Sorry, main abhi ye jaankari check nahi kar paaya. Maine aapka sawal hamari team "
            "ke ek person ko bhej diya hai, wo aapko wapas call karenge."
        ),
    },
    "please_speak_answer": {
        "en": "Please answer in a few words, or press 1 to confirm, 2 to cancel, or 3 to reschedule.",
        "hi": "कृपया कुछ शब्दों में जवाब दें, या 1 कन्फर्म, 2 रद्द, या 3 समय बदलने के लिए दबाएँ।",
        "hinglish": "Please kuch shabdon mein jawab dein, ya 1 confirm, 2 cancel, ya 3 "
        "reschedule ke liye dabayein.",
    },
    "reschedule_start": {
        "en": "No problem, let's find another time for your visit.",
        "hi": "कोई बात नहीं, आइए आपकी विज़िट के लिए कोई और समय तय करते हैं।",
        "hinglish": "Koi baat nahi, chaliye aapki visit ke liye koi aur time dekhte hain.",
    },
    "handoff_after_invalid": {
        "en": (
            "I still could not get a valid choice, so I have asked a person from our team to "
            "call you back. Your visit stays reserved for now. Thank you."
        ),
        "hi": (
            "मुझे अभी भी सही विकल्प नहीं मिला, इसलिए मैंने हमारी टीम के एक व्यक्ति से आपको वापस "
            "कॉल करने के लिए कहा है। आपकी विज़िट अभी सुरक्षित रहेगी। धन्यवाद।"
        ),
        "hinglish": (
            "Mujhe abhi bhi sahi option nahi mila, isliye maine hamari team ke ek person se "
            "aapko wapas call karne ke liye kaha hai. Aapki visit abhi reserved rahegi. Thank you."
        ),
    },
    "no_answer_end": {
        "en": (
            "We could not reach you after two tries. Your visit is on hold and a person from "
            "our team will call you back. Thank you."
        ),
        "hi": (
            "दो बार कोशिश के बाद भी आपसे संपर्क नहीं हो पाया। आपकी विज़िट होल्ड पर है और हमारी "
            "टीम का एक व्यक्ति आपको वापस कॉल करेगा। धन्यवाद।"
        ),
        "hinglish": (
            "Do baar try karne ke baad bhi aapse contact nahi ho paaya. Aapki visit hold par "
            "hai aur hamari team ka ek person aapko wapas call karega. Thank you."
        ),
    },
    "review_summary": {
        "en": "All calls are done. Review the open cases, then commit the schedule.",
        "hi": "सभी कॉल पूरे हो गए। खुले मामलों की समीक्षा करें, फिर शेड्यूल कमिट करें।",
        "hinglish": "Saare calls poore ho gaye. Open cases review karein, phir schedule commit karein.",
    },
}


def t(name: str, lang: str | None = "en", **kwargs: object) -> str:
    """Return the message ``name`` in ``lang`` with ``kwargs`` substituted."""
    variants = MESSAGES.get(name)
    if variants is None:
        raise KeyError(f"Unknown message key: {name}")
    template = variants.get(_lang(lang), variants["en"])
    return template.format(**kwargs) if kwargs else template
