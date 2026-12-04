Two dashboard tests wait for the page title

- The Findings tab's and the project page's tests read the page's title at once, though it takes the project's name only once that has loaded; on CI's slower runner the Findings test lost the race and failed the frontend job. Both now wait for the title.
