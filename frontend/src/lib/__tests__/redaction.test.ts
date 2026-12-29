import { describe, expect, it } from "vitest";
import { maskSensitiveText } from "@/lib/redaction";

describe("maskSensitiveText", () => {
  it.each([
    ["card 4111 1111 1111 1111 please", "card •••• please"],
    ["card 4111.1111.1111.1111 please", "card •••• please"],
    ["card 4111  1111  1111  1111 please", "card •••• please"],
    ["card 4111–1111–1111–1111 please", "card •••• please"],
    ["card 378282246310005.", "card ••••."],
    ["my social is 123-45-6789", "my social is ••••"],
    ["my social is 123 45 6789", "my social is ••••"],
    ["my SSN is 123456789", "my SSN is ••••"],
    ["mi número de seguro social es 123456789", "mi número de seguro social es ••••"],
    ["CVV 739", "CVV •••"],
    ["the security code is 7391", "the security code is •••"],
    ["código de seguridad es 739", "código de seguridad es •••"],
    ["Codigo de verificación de la tarjeta: 739", "Codigo de verificación de la tarjeta: •••"],
    ["code de sécurité est 739", "code de sécurité est •••"],
    ["cryptogramme visuel est 739", "cryptogramme visuel est •••"],
  ])("masks %j", (spoken, shown) => {
    expect(maskSensitiveText(spoken)).toBe(shown);
  });

  it.each([
    "call me on +1 555 010 0100",
    "I want to dispute a charge of $4,200",
    "case HO-0785D64E, card ending in 4921",
  ])("leaves %j readable", (spoken) => {
    expect(maskSensitiveText(spoken)).toBe(spoken);
  });
});
