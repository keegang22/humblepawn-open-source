import { APP_NAME, CONTACT_EMAIL, SUPPORT_URL } from "./brand";

export interface FuturePlanItem {
  id: string;
  title: string;
  tooltip?: string;
  hasCopyEmail?: boolean;
}

export const SUPPORT_CONTENT = {
  title: `Support ${APP_NAME}`,
  introPrefix:
    "Support the project. Send me some funds to support, or if you want to help out, send me an email at",
  contactEmail: CONTACT_EMAIL,
  supportUrl: SUPPORT_URL,
  supportButtonLabel: "Support the Project",
  taxDisclaimer:
    "Optional support tip via Ko-fi (Stripe / PayPal) — not a tax-deductible charitable donation.",
  futurePlansHeading: "Future Plans",
  futurePlans: [
    {
      id: "cloud-engine",
      title: "Cloud engine analysis",
    },
    {
      id: "better-servers",
      title: "Better servers",
      tooltip:
        "Currently I use free servers for the site which means the site can't handle a large amount of users, and I'd love for everyone to have access to free, quality AI analysis.",
    },
    {
      id: "mobile-apps",
      title: "Apps for iOS and Google Play",
    },
    {
      id: "feedback",
      title: "Anything else you'd like me to implement?",
      hasCopyEmail: true,
    },
  ] satisfies FuturePlanItem[],
  aboutHeading: `What is ${APP_NAME}?`,
  aboutBody:
    "I created this project to fill a hole in the chess world that I would personally appreciate. There are way too many sites out there that charge money for services that I could hopefully aggregate for free.",
} as const;
