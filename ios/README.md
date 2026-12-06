# GA Chauffeur — Native iOS App (True Background GPS)

Native iOS wrapper for `https://dispatch.gachauffeurs.co.uk/driver` built with Swift, `WKWebView`, and `CoreLocation` background location tracking.

## What It Does
- **True background GPS:** Starts automatically when the chauffeur swipes **En route** (`EN_ROUTE`, `ARRIVED`, `ON_BOARD`, `NEXT_STOP`, `DROPPED_OFF`) and posts live coordinates every ~15 seconds / 60m directly to `https://dispatch.gachauffeurs.co.uk/api/driver/location` — **even when the iPhone screen is locked or while using Waze / Google Maps**.
- **Battery friendly:** Stops GPS automatically the moment the job is marked **Completed** (or cancelled from Dispatch).
- **Zero duplicate UI:** Loads the live `GA Chauffeur App` (`https://dispatch.gachauffeurs.co.uk/driver`) so all booking updates, amendment popups, History, Messages, and Parking Receipts stay automatically up to date.

## How to Install on iPhone (Xcode 16.4)

### Option A — Test on Your Own iPhone Today (Free Apple ID)
1. Double-click `ios/GA Chauffeur.xcodeproj` to open it in **Xcode 16.4**.
2. Click **GA Chauffeur** (blue project icon) → **Signing & Capabilities** → sign in with your Apple ID under **Team** (leave *Automatically manage signing* ticked).
3. Plug your iPhone into your Mac via USB, select your iPhone in Xcode's top device bar, and press **▶ Run** (`⌘R`).
4. On your iPhone: **Settings → General → VPN & Device Management** → trust your developer certificate.
5. Open **GA Chauffeur**, sign in, and when prompted for Location choose **Allow While Using App** → then **Change to Always Allow** (or **Settings → GA Chauffeur → Location → Always**).
*(Note: Free Apple ID installs expire after 7 days and require re-running from Xcode.)*

### Option B — Permanent Install for All Chauffeurs (Apple Developer Program — £79/year)
1. Enroll at https://developer.apple.com/programs/ (£79/year).
2. In Xcode → **Signing & Capabilities**, select your paid Apple Developer Team.
3. Choose **Any iOS Device (arm64)** in the top bar → **Product → Archive** → **Distribute App → TestFlight & App Store**.
4. Invite all chauffeurs by email in **App Store Connect → TestFlight** (or publish as an Unlisted App Store app so it never expires).
