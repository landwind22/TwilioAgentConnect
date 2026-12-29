// The separators and labels are those of backend/src/voice_agent/security/redaction.py.
const SEPARATOR = "[ \\t.\\-\\u2013\\u2014]";
const NUMBER_WORD = "(?:\\s+(?:number|n[úu]mero|num[ée]ro))?";
const SSN_LABELS = "(?:ssn|nss|nir|social\\s+security|seguro\\s+social|s[ée]curit[ée]\\s+sociale)";
const CVV_LABELS =
  "(?:cvv2?|cvc2?|security\\s+code|card\\s+verification(?:\\s+code)?|" +
  "c[óo]digo\\s+de\\s+seguridad|c[óo]digo\\s+de\\s+verificaci[óo]n(?:\\s+de\\s+(?:la\\s+)?tarjeta)?|" +
  "code\\s+de\\s+s[ée]curit[ée]|code\\s+de\\s+v[ée]rification(?:\\s+de\\s+(?:la\\s+)?carte)?|" +
  "cryptogramme(?:\\s+visuel)?)";

const MASKS: Array<[RegExp, string]> = [
  [new RegExp(`(?:\\d${SEPARATOR}{0,2}){12,}\\d`, "g"), "••••"],
  [new RegExp(`(^|\\D)\\d{3}${SEPARATOR}{1,2}\\d{2}${SEPARATOR}{1,2}\\d{4}(?!\\d)`, "g"), "$1••••"],
  [new RegExp(`\\b(${SSN_LABELS}${NUMBER_WORD}\\D{0,12})\\d{9,}`, "gi"), "$1••••"],
  [new RegExp(`\\b(${CVV_LABELS}${NUMBER_WORD}\\D{0,12})\\d{3,}`, "gi"), "$1•••"],
];

export function maskSensitiveText(text: string): string {
  return MASKS.reduce((masked, [pattern, mask]) => masked.replace(pattern, mask), text);
}

export function maskDigits(text: string): string {
  return text.replace(/\d/g, "•");
}
