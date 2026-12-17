export const MIN_PASSWORD_LENGTH = 10;

export type PasswordStrength = "empty" | "short" | "weak" | "fair" | "strong";

const COMMON = /^(?:password|passw0rd|qwerty|letmein|welcome|admin|iloveyou|abc123|123456|1234567890|0123456789)/i;

/**
 * A rough guide shown while someone types a new password. It rewards length first and
 * variety second, and calls out the patterns people reach for when told to add a digit.
 */
export function passwordStrength(password: string): PasswordStrength {
  if (!password) return "empty";
  if (password.length < MIN_PASSWORD_LENGTH) return "short";
  if (COMMON.test(password) || /^(.)\1+$/.test(password) || new Set(password).size < 4) return "weak";
  const classes = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((re) => re.test(password)).length;
  const points = classes + (password.length >= 14 ? 1 : 0) + (password.length >= 18 ? 1 : 0);
  if (points <= 1) return "weak";
  return points >= 4 ? "strong" : "fair";
}

/** How many of the four meter segments to fill. */
export const STRENGTH_LEVEL: Record<PasswordStrength, number> = { empty: 0, short: 1, weak: 2, fair: 3, strong: 4 };
