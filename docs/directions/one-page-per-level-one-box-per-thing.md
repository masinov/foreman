# One page per level, one box per thing

- Date: 2026-12-28 to 2026-12-29 (the owner)

The layout sprint (FOR-401 to FOR-408) was built and the owner looked at it. Claude
then drew the pages again, many times. These are the owner's words that decided the
design, in order.

> "There is plenty wrong with the design overall. Look at the component separation. Overview, Sprints, etc. The header titles, then the section subtitles, then the content all blend in into a barely distinguishable unit that is only defined by the shade of gray of the background and a slightly larger bold type. It looks like an excel sheet."

> "I do not get why some components get a margin around them on a side and the ones that touch the ends don't though, and I also do not get the ordering of the elements inside the pages. [...] Please make choices that are grounded in thought and take as much time reasoning through them as necessary."

> "This design you made, the fix you applied included, makes everything extremely wide, homogeneizes importance of components with Needs you reading exactly the same as Current sprint and Finished sprints and all the rest of titles."

Claude wrote what it took the problem to be: "You open a page and can't tell what the
pieces are. "Needs you", the current sprint and the server's state should each look
like a separate thing, with a clear start and end, a title that is obviously a title,
and content that obviously belongs to it." The owner:

> "exactly. It also give the same "meaning" to all the components. Needs you has the same structure as Next sprints, and they are different things, wereas Next sprints and finished sprints are more or less the same category and make sense to have a similar placement and design. There is no hierarchy, no isolation of functions, no separation, only lines with one or other highlight and that is it. [...] I think one possible solution for this may be adding some styled background that is not just pure black to the top header and left bar. You could use a soft isocline map design or something similar. Abstract, discreet and makes it pop a bit over the inner elements."

> "Why are some things for no reason split in two columns? Needs you has two different columns for the two sprints that need me in this example. What if there were 3 sprints?"

> "I like this. However I wonder why Needs you doesn't have a horizontal line below it and Next sprints does have one? What logic are you following?"

> "Dude you turned the tabs into their own header. Does that make sense to you? You showed a pciture (backlog) where the only content under the Tasks tab is a search bar! Tasks 6 Findings 324, Filter the backlog. Then in another component the To plan 6 and the list of tasks. [...] Is there any possibility you could check the consistency and logic of the things you are going to develop before doing them?"

> "makes better sense yes."

On the pages of a project:

> "What exactly is the difference between Overview and Sprints?"

> "What you did was take overview from the original place it used to have in the design, which was a single tab in the Sprints view, and turn it into a glorified repetition of the Sprint's view. [...] I think the granularity Project, Sprint and task is what makes sense."

**Claude, 2026-12-29.** A project had no Overview before 2026-12-27: it opened on
Sprints. Claude added it when redrawing the left bar and did not say that it was a
new page. It goes. Needs you is both on Projects, for every project, and on a
project's own page.

On the pattern of the frame, after contour lines, a bifurcation diagram and the bands
of a strange attractor:

> "Looks nice in the sign in, but not so nice in the side bars. I think something more geometric will look better there tbh."

> "Arcs everywhere, including login. Render that first though please."

Asked whether to go on, with a sprint's title moved from the top bar onto its page:

> "Implement it."

What it led to: `docs/design/look/README.md`, written anew with drawings of the main
pages, "Third round, 2026-12-29" in `docs/design/dashboard-v7/README.md`, and the
amendment of 2026-12-29 in ADR-0020.
