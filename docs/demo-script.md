# Grandee Indie Track demo

## Submission copy

**Description (157 characters)**  
Grandee helps Nigerian quantity surveyors turn architectural PDFs into editable bills of quantities, with drawing evidence behind each count and measurement.

Track: Indie. Builder names, registered coding agent, Nexus model option and one verified Nexus contribution: **builder to supply from the registered account**. The build log documents Claude Code for the original local implementation and Codex for this release pass. Neither establishes that those sessions used Nexus.

## Inputs and preparation

Run `bash scripts/local-demo.sh --measured` and open `http://127.0.0.1:5175`. Use a fresh demo project for each input. Use the first-floor plan of the Octagon House, HABS DC-25, sheet 3 of 12, for the real-input segment. The Library of Congress catalogues the measured drawing and Wikimedia Commons identifies this asset as public domain in the United States. Credit HABS and the Library of Congress on screen. The local PDF wraps the scan and preserves its aspect ratio. [Library of Congress catalogue](https://www.loc.gov/resource/hhh.dc0195.sheet/?sp=3) · [Asset and rights record](https://commons.wikimedia.org/wiki/File:Octagon_House,_1799_(1741)_New_York_Avenue,_Northwest,_Washington,_District_of_Columbia,_DC_HABS_DC,WASH,8-_(sheet_3_of_12).png)

Use the generated `measured-control.pdf` for the price and measurement segment. The launch command prints its path. The control dimensions and rates are synthetic; keep this project separate from the archival drawing. Leave private drawings, private evidence and the dashboard out of the recording.

## Screen actions and human narration

| Screen action | Human narration |
| --- | --- |
| Create a project. Upload the Octagon House PDF. Zoom to one first-floor door. Place a Door marker and generate the door count row. | “I’m building for quantity surveyors in Nigeria. When a drawing changes, checking where a bill quantity came from takes time. I’m using this real archival plan to show the link. I picked this opening myself.” |
| Select the count row and click its source reference. Mark a second visible door of the same specification, check the count increment, then use Undo if correcting an accidental placement. | “This line takes me back to the exact sheet and marker. Adding the second physical opening changes the count from one to two. I can undo and check the source again.” |
| Switch to the labelled synthetic control. Open the masonry measurement and highlight the hosted door and its deduction. | “These are controlled dimensions and demonstration rates. This six-metre wall is three metres high. The door and two windows leave 13.23 square metres of blockwork and 26.46 square metres of plaster for two faces.” |
| Change the door to 1,000 mm in the inspector. In the specification dialog show which rates and approvals change. Choose NGN 90,000 for the new door row. Preview and apply the reopened deductions. | “The door stays one occurrence. I changed its width, explicitly priced the new specification and reviewed the affected deductions. Blockwork is now 13.02 square metres and plaster is 26.04.” |
| Show the priced subtotal and missing-rate badge, the priced issue refusal and the explicit quantity-only choice. If demonstrating the priced issue, enter the control’s agreed zero rate on Painting and complete review. Download reviewed workbook and annotated PDF through the UI. | “With one blank rate, NGN 620,422 is the priced subtotal. I can issue the verified quantities on their own, or enter the missing rate before issuing prices. The workbook carries editable formulas and the annotated PDF points back to the drawing.” |
| Show the recorded coding contribution with its before/after engineering evidence, without opening credentials or the dashboard. | “I used **[registered coding agent]** with **[registered Nexus model option]** to **[builder-confirmed engineering task and observed result]**. My favorite feature about Fireworks Nexus is **[builder-confirmed feature and example from this build]**.” |

Use the builder’s own voice in any language. The organiser disqualifies AI-generated voiceover. Verify the screen and exports are legible. Close personal tabs before recording. [Submission guide](https://ultra-fast-buildathon.fireworks.ai/what-to-submit)

## Private submission checklist

- Each builder confirms their registered track and model option. Complete the contribution sentence with work they can explain and evidence they can show.
- Capture Analytics → Usage with total tokens, model names and build dates where visible. Capture Savings with estimated savings and spend.
- Redact credentials, private prompts, unrelated identifiers and payment details. Add a short contribution note and keep both screenshots in the designated private channel.
- Each registered teammate checks the private proof and confirms dashboard readiness before the designated builder submits. Save a timestamped copy of the eventual entry and test the public links.
