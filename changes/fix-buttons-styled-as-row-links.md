# Buttons written as row links no longer look like the browser's buttons

- "See what changed" and "Mark as read" under Rests on, and the accept buttons on a task's frozen files, showed as grey bordered browser buttons: the `row-link` class only set a hover colour, which suits a link and not a button. A button with that class now looks like a link, faintly underlined as an action picked in place.
- The design-rule tests read the stylesheets for the first time: in tests a stylesheet imported as text was empty, so no rule about colours and sizes had ever been checked. They now read the files, and list the 12 sizes written in stylesheets before then, which are to move into `tokens.css`.
