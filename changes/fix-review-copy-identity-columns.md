A review's database copy is made when the project has moves and facts on record

- The copy listed every column in its inserts, and the two ledgers number their rows with a column the database generates (`seq`), which Postgres refuses a value for. Once a project had one recorded move, a review step got no database copy and no screenshots.
- The copy now keeps the source's numbers for such a column and sets the copy's next number past them.
