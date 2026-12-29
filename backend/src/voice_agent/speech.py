"""Every deterministic sentence a caller can hear, in each supported language.

Audit reasons are written for operators; these are written for callers. Keep the two apart so an
internal tool name or instruction is never read aloud.
"""

from dataclasses import dataclass

DEFAULT_LANGUAGE = "en-US"
SUPPORTED_LANGUAGES: tuple[str, ...] = ("en-US", "es-US", "fr-FR")


@dataclass(frozen=True)
class Phrase:
    en: str
    es: str
    fr: str

    def bind(self, **values: object) -> "Phrase":
        return Phrase(
            en=self.en.format(**values),
            es=self.es.format(**values),
            fr=self.fr.format(**values),
        )

    def text(self, language: str | None = DEFAULT_LANGUAGE) -> str:
        if language == "es-US":
            return self.es
        if language == "fr-FR":
            return self.fr
        return self.en


SILENT = Phrase("", "", "")

RECONNECT_VERIFIED = Phrase(
    "Welcome back—I still have your verified session right where we left off. "
    "How would you like to continue?",
    "Qué bueno tenerle de vuelta. Su sesión verificada sigue activa. ¿Cómo desea continuar?",
    "Bon retour. Votre session vérifiée est toujours active. Comment souhaitez-vous continuer ?",
)
RECONNECT_UNVERIFIED = Phrase(
    "Welcome back—we are reconnected. Please continue or enter your four-digit PIN.",
    "Ya estamos conectados de nuevo. Continúe o ingrese su PIN de cuatro dígitos.",
    "Nous sommes reconnectés. Continuez ou saisissez votre code PIN à quatre chiffres.",
)
VERIFIED = Phrase(
    "Thank you{name}. Your identity is verified. "
    "Would you like me to review your flagged charges, freeze your card, or open a dispute?",
    "Gracias{name}. Su identidad está verificada. "
    "¿Desea que revise los cargos marcados, congele su tarjeta o abra una disputa?",
    "Merci{name}. Votre identité est vérifiée. "
    "Souhaitez-vous que j'examine les débits signalés, bloque votre carte ou ouvre une contestation ?",
)
CODE_MISMATCH = Phrase(
    "That code did not match. You have {remaining} attempt(s) remaining.",
    "Ese código no coincide. Le quedan {remaining} intento(s).",
    "Ce code ne correspond pas. Il vous reste {remaining} essai(s).",
)
VERIFICATION_LOCKOUT = Phrase(
    "Maximum verification attempts reached. Transferring you to a fraud specialist.",
    "Alcanzó el máximo de intentos. Le transfiero con un especialista en fraude.",
    "Nombre maximal d'essais atteint. Je vous transfère à un spécialiste de la fraude.",
)
TRANSFER_UNDERWAY = Phrase(
    "I am already connecting you to a specialist who will take it from here.",
    "Ya le estoy comunicando con un especialista que continuará con usted.",
    "Je vous mets déjà en relation avec un spécialiste qui prendra la suite.",
)
NEEDS_DISCLOSURE = Phrase(
    "Before I can open your account, I need to let you know this call is recorded for your security.",
    "Antes de abrir su cuenta, debo informarle que esta llamada se graba por su seguridad.",
    "Avant d'accéder à votre compte, je dois vous informer que cet appel est enregistré pour votre sécurité.",
)
NEEDS_PIN = Phrase(
    "To protect your account, I cannot do that until I have verified you. "
    "Please enter your four-digit PIN on your phone keypad.",
    "Para proteger su cuenta, no puedo hacerlo hasta verificar su identidad. "
    "Ingrese su PIN de cuatro dígitos en el teclado del teléfono.",
    "Pour protéger votre compte, je ne peux pas le faire avant de vous avoir identifié. "
    "Saisissez votre code PIN à quatre chiffres sur le clavier du téléphone.",
)
INVALID_AMOUNT = Phrase(
    "I did not catch the dollar amount of that charge. How much was it for?",
    "No entendí el monto de ese cargo. ¿De cuánto fue?",
    "Je n'ai pas saisi le montant de ce débit. De combien était-il ?",
)
OVER_LIMIT = Phrase(
    "A dispute of ${amount} is above the ${limit} I can file on my own, "
    "so I am bringing in a senior fraud specialist who will already have your details.",
    "Una disputa de ${amount} supera los ${limit} que puedo tramitar por mi cuenta, "
    "así que le comunico con un especialista que ya tendrá sus datos.",
    "Une contestation de ${amount} dépasse les ${limit} que je peux traiter seul ; "
    "je vous passe un spécialiste qui aura déjà votre dossier.",
)
RISK_REVIEW = Phrase(
    "We have seen unusual activity on this phone line, so a specialist needs to finish this with you.",
    "Detectamos actividad inusual en esta línea, así que un especialista debe terminar esto con usted.",
    "Nous avons détecté une activité inhabituelle sur cette ligne ; un spécialiste doit terminer avec vous.",
)
HUMAN_REQUESTED = Phrase(
    "Of course. I am connecting you to a fraud specialist now and passing along "
    "your case summary so you will not need to repeat yourself.",
    "Por supuesto. Le comunico ahora con un especialista en fraude y le paso "
    "el resumen de su caso para que no tenga que repetir nada.",
    "Bien sûr. Je vous mets en relation avec un spécialiste de la fraude et je lui transmets "
    "le résumé de votre dossier pour que vous n'ayez rien à répéter.",
)
DID_NOT_CATCH = Phrase(
    "I am sorry, I did not catch that. Could you say it again, or would you like a specialist?",
    "Lo siento, no le entendí. ¿Puede repetirlo, o prefiere hablar con un especialista?",
    "Désolé, je n'ai pas compris. Pouvez-vous répéter, ou préférez-vous un spécialiste ?",
)
HANDOFF_ANNOUNCEMENT = Phrase(
    "Connecting you now to a fraud specialist who already has your case summary.",
    "Le comunico ahora con un especialista en fraude que ya tiene el resumen de su caso.",
    "Je vous mets en relation avec un spécialiste de la fraude qui a déjà votre dossier.",
)

NO_FLAGGED_CHARGES = Phrase(
    "I reviewed your recent account activity and did not find any flagged transactions.",
    "Revisé la actividad reciente de su cuenta y no encontré transacciones marcadas.",
    "J'ai examiné l'activité récente de votre compte et n'ai trouvé aucune transaction signalée.",
)
FLAGGED_CHARGE = Phrase(
    "${amount} at {merchant} in {location}",
    "${amount} en {merchant}, {location}",
    "${amount} chez {merchant}, {location}",
)
FLAGGED_CHARGES = Phrase(
    "I found {count} flagged charge(s): {details}. "
    "Would you like me to freeze your card and open a dispute?",
    "Encontré {count} cargo(s) marcado(s): {details}. "
    "¿Desea que congele su tarjeta y abra una disputa?",
    "J'ai trouvé {count} débit(s) signalé(s) : {details}. "
    "Souhaitez-vous que je bloque votre carte et ouvre une contestation ?",
)
CARD_FROZEN = Phrase(
    "Done. Your card ending in {last4} is now frozen so no new charges can go through. "
    "Would you like me to open a dispute or order an expedited replacement card?",
    "Listo. Su tarjeta terminada en {last4} está congelada y no se aceptarán cargos nuevos. "
    "¿Desea que abra una disputa o pida una tarjeta de reemplazo urgente?",
    "C'est fait. Votre carte se terminant par {last4} est bloquée et aucun nouveau débit ne passera. "
    "Souhaitez-vous que j'ouvre une contestation ou commande une carte de remplacement en urgence ?",
)
NO_ACTIVE_CARD = Phrase(
    "I could not locate an active card on this profile. Let me bring in a specialist.",
    "No encontré una tarjeta activa en este perfil. Le comunico con un especialista.",
    "Je n'ai trouvé aucune carte active sur ce profil. Je vous passe un spécialiste.",
)
DISPUTE_OPENED = Phrase(
    "I have opened fraud dispute {dispute_id} for ${amount} at {merchant}. "
    "A provisional credit review starts immediately, and we have logged this in your case summary.",
    "Abrí la disputa por fraude {dispute_id} por ${amount} en {merchant}. "
    "La revisión del crédito provisional empieza de inmediato y quedó registrada en su caso.",
    "J'ai ouvert la contestation {dispute_id} de ${amount} chez {merchant}. "
    "L'examen du crédit provisoire commence immédiatement et figure dans votre dossier.",
)
DISPUTE_OPENED_SYNC_PENDING = Phrase(
    "I have opened fraud dispute {dispute_id} for ${amount} at {merchant}. "
    "A provisional credit review starts immediately, and your dispute is saved.",
    "Abrí la disputa por fraude {dispute_id} por ${amount} en {merchant}. "
    "La revisión del crédito provisional empieza de inmediato y su disputa está guardada.",
    "J'ai ouvert la contestation {dispute_id} de ${amount} chez {merchant}. "
    "L'examen du crédit provisoire commence immédiatement et votre contestation est enregistrée.",
)
REPLACEMENT_UNAVAILABLE = Phrase(
    "Automated replacement card fulfillment is unavailable right now. "
    "I will transfer you to a fraud specialist to complete the replacement request.",
    "El pedido automático de tarjetas no está disponible en este momento. "
    "Le transfiero con un especialista para completar su solicitud.",
    "La commande automatique de carte est indisponible pour le moment. "
    "Je vous transfère à un spécialiste pour finaliser la demande.",
)
PAYMENT_LINK_UNAVAILABLE = Phrase(
    "For your security, I never accept full card numbers or security codes over voice. "
    "SMS link delivery is unavailable right now, so I will transfer you to a specialist.",
    "Por su seguridad, nunca acepto números de tarjeta ni códigos de seguridad por voz. "
    "El envío de enlaces por SMS no está disponible, así que le transfiero con un especialista.",
    "Pour votre sécurité, je n'accepte jamais de numéro de carte ni de code de sécurité à l'oral. "
    "L'envoi de lien par SMS est indisponible ; je vous transfère à un spécialiste.",
)
ESCALATING = Phrase(
    "Connecting you right away to a fraud specialist who will already have your case context.",
    "Le comunico de inmediato con un especialista en fraude que ya tendrá el contexto de su caso.",
    "Je vous mets tout de suite en relation avec un spécialiste qui aura déjà votre dossier.",
)

FILLER_TRANSACTIONS = Phrase(
    "I am pulling up your recent card activity now—just a moment.",
    "Estoy consultando la actividad reciente de su tarjeta, un momento.",
    "Je consulte l'activité récente de votre carte, un instant.",
)
FALLBACK_TRANSACTIONS = Phrase(
    "Our transaction service is taking longer than expected. "
    "I will keep your line open and can freeze your card or bring in a specialist right away.",
    "Nuestro servicio de transacciones está tardando más de lo esperado. "
    "Sigo en la línea y puedo congelar su tarjeta o comunicarle con un especialista ahora mismo.",
    "Notre service de transactions prend plus de temps que prévu. "
    "Je reste en ligne et peux bloquer votre carte ou vous passer un spécialiste tout de suite.",
)
FILLER_FREEZE = Phrase(
    "I am locking your card now to block any further charges.",
    "Estoy bloqueando su tarjeta para impedir más cargos.",
    "Je bloque votre carte pour empêcher tout nouveau débit.",
)
FALLBACK_FREEZE = Phrase(
    "The card lock service timed out. Let me transfer you straight to a fraud specialist "
    "to complete the freeze immediately.",
    "El servicio de bloqueo no respondió a tiempo. Le transfiero con un especialista "
    "para completar el bloqueo de inmediato.",
    "Le service de blocage n'a pas répondu à temps. Je vous transfère à un spécialiste "
    "pour finaliser le blocage immédiatement.",
)
FILLER_DISPUTE = Phrase(
    "I am opening a formal fraud claim for that charge now.",
    "Estoy abriendo un reclamo formal por ese cargo.",
    "J'ouvre une réclamation officielle pour ce débit.",
)
FALLBACK_DISPUTE = Phrase(
    "The dispute system did not respond in time. I have noted your claim and can connect "
    "you with a specialist to finish filing without starting over.",
    "El sistema de disputas no respondió a tiempo. Tomé nota de su reclamo y puedo comunicarle "
    "con un especialista para terminar sin empezar de nuevo.",
    "Le système de contestation n'a pas répondu à temps. J'ai noté votre réclamation et peux vous "
    "passer un spécialiste pour terminer sans tout recommencer.",
)
FILLER_REPLACEMENT = Phrase(
    "I am checking expedited replacement card delivery options for you.",
    "Estoy revisando las opciones de envío urgente de su tarjeta nueva.",
    "Je vérifie les options de livraison rapide pour votre nouvelle carte.",
)
FALLBACK_REPLACEMENT = Phrase(
    "Replacement ordering is temporarily slow. Let me have a specialist finalize shipment for you.",
    "El pedido de tarjetas está lento en este momento. Un especialista finalizará el envío.",
    "La commande de carte est momentanément lente. Un spécialiste finalisera l'envoi.",
)
FILLER_PAYMENT_LINK = Phrase(
    "I am checking the secure way to take those details.",
    "Estoy revisando la forma segura de recibir esos datos.",
    "Je vérifie le moyen sécurisé de recueillir ces informations.",
)
FALLBACK_PAYMENT_LINK = Phrase(
    "I could not send the SMS link right now. Please do not read card numbers aloud; "
    "I can connect you to a specialist instead.",
    "No pude enviar el enlace por SMS. No lea números de tarjeta en voz alta; "
    "puedo comunicarle con un especialista.",
    "Je n'ai pas pu envoyer le lien par SMS. Ne lisez pas de numéro de carte à voix haute ; "
    "je peux vous passer un spécialiste.",
)
FALLBACK_ESCALATE = Phrase(
    "Transferring you now to a fraud specialist with your case summary.",
    "Le transfiero ahora con un especialista en fraude con el resumen de su caso.",
    "Je vous transfère maintenant à un spécialiste avec le résumé de votre dossier.",
)

MOCK_ASK_PIN = Phrase(
    "I can help secure your account right away. Before I access your transactions or lock your card, "
    "please enter your four-digit PIN using your phone keypad.",
    "Puedo ayudarle a proteger su cuenta ahora mismo. Antes de ver sus transacciones o bloquear su "
    "tarjeta, ingrese su PIN de cuatro dígitos en el teclado del teléfono.",
    "Je peux vous aider à sécuriser votre compte tout de suite. Avant d'accéder à vos transactions ou "
    "de bloquer votre carte, saisissez votre code PIN à quatre chiffres sur le clavier.",
)
MOCK_OFFER_HELP = Phrase(
    "Your identity is verified. Would you like me to review your recent flagged transactions, "
    "freeze your card immediately, open a dispute, or connect you to a fraud specialist?",
    "Su identidad está verificada. ¿Desea que revise las transacciones marcadas, congele su tarjeta, "
    "abra una disputa o le comunique con un especialista?",
    "Votre identité est vérifiée. Souhaitez-vous que j'examine les transactions signalées, bloque votre "
    "carte, ouvre une contestation ou vous passe un spécialiste ?",
)
