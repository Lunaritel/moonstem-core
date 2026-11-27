"""A small, realistic memory plus questions with known right answers, for measuring recall quality.

Used by tests/test_recall.py and by `python -m tests.eval` (prints a keyword-vs-pipeline report).
"""

# (title, body, space). [[links]] and #tags work as usual.
REAL = [
    # school: biology
    ("Mitochondria", "The mitochondria is the powerhouse of the cell. It makes ATP through [[Cellular respiration]]. #biology", "school"),
    ("Cellular respiration", "Cells break glucose down with oxygen to release energy as ATP. Steps: glycolysis, Krebs cycle, electron transport chain. #biology", "school"),
    ("Photosynthesis", "Plants turn sunlight, water and carbon dioxide into glucose and oxygen inside the chloroplast. #biology", "school"),
    ("DNA", "DNA is a double helix made of nucleotides (A, T, C, G). It stores genetic information in the nucleus. #biology", "school"),
    ("Genes and alleles", "A gene is a section of DNA that codes for a protein. Different versions of a gene are called alleles. #biology", "school"),
    ("Mitosis", "Mitosis is cell division that makes two identical cells: prophase, metaphase, anaphase, telophase. #biology", "school"),
    ("Biology test", "Biology unit test on Friday Nov 14. Covers [[Cellular respiration]], [[Photosynthesis]] and [[Mitosis]]. #biology", "school"),
    ("Biology teacher", "Mr. Alvarez teaches my biology class, period 3, room 214. He gives partial credit if you show work. #biology", "school"),
    ("Science fair", "Science fair project idea: measuring how caffeine affects plant growth. Proposal due Jan 10. #biology", "school"),
    # school: history
    ("WW1 causes", "World War 1 causes: militarism, alliances, imperialism, nationalism. The trigger was the assassination of Archduke Franz Ferdinand in 1914. #history", "school"),
    ("Trench warfare", "Trench warfare on the Western Front in World War 1: stalemate, mud, disease, machine guns. #history", "school"),
    ("Treaty of Versailles", "Ended World War 1 in 1919. Germany had to accept blame, pay reparations and lose territory. #history", "school"),
    ("History essay", "History essay due Dec 2 on whether the [[Treaty of Versailles]] caused World War 2. Need 5 sources. #history", "school"),
    # school: math
    ("Quadratic formula", "x = (-b ± sqrt(b² - 4ac)) / 2a. Solves any quadratic equation; use it when factoring is hard. #math", "school"),
    ("Factoring quadratics", "Factor quadratics by finding two numbers that multiply to c and add to b. #math", "school"),
    ("Math homework", "Algebra homework: problems 1-30 on page 212, quadratics, due Thursday. #math", "school"),
    ("Pythagorean theorem", "a² + b² = c² for right triangles; c is the hypotenuse. #math", "school"),
    # school: english & spanish
    ("English essay on Dune", "English class essay analyzing power and religion in [[Dune]]. Due Nov 21. Thesis: Paul becomes what he fears. #english", "school"),
    ("English teacher", "Ms. Chen teaches English. She wants MLA citations and a clear thesis in the first paragraph. #english", "school"),
    ("Vocabulary list", "English vocab: ubiquitous, ephemeral, pragmatic, benevolent, cynical. Quiz Monday. #english", "school"),
    ("Spanish class", "Spanish 2 with Señora Ruiz. Struggling with preterite vs imperfect past tense grammar. #spanish", "school"),
    # habits
    ("Gym routine", "I lift weights Monday, Wednesday and Friday mornings: squats, bench press, rows. #fitness", "habits"),
    ("Running", "I run 3 miles on Saturdays at the park, around a 9 minute pace. #fitness", "habits"),
    ("Protein goal", "I try to eat about 140g of protein a day: eggs, chicken, Greek yogurt, protein shakes. #food", "habits"),
    ("Sleep schedule", "I usually go to bed around 1am and wake at 7:30am on school days. Trying to sleep by midnight. #sleep", "habits"),
    ("Study habits", "I focus best studying late at night with lo-fi music and my phone in another room. Pomodoro: 25 min work, 5 min break.", "habits"),
    ("Coffee", "One iced coffee in the morning; any later and I can't fall asleep. #sleep", "habits"),
    ("Breakfast", "Breakfast is usually oatmeal with banana and peanut butter. #food", "habits"),
    ("Allergies", "Allergic to shellfish (avoid shrimp, crab, lobster). Mild allergy to cats.", "habits"),
    # hobbies
    ("Guitar", "Learning acoustic guitar for 6 months. Know G, C, D, Em chords; working on barre chords and fingerpicking. #guitar", "hobbies"),
    ("Guitar songs", "Songs I'm learning on guitar: Wonderwall, Blackbird, and Riptide. #guitar", "hobbies"),
    ("Dune", "Dune by Frank Herbert, a sci-fi novel I'm reading for fun and for English. Set on the desert planet [[Arrakis]]. Main character: [[Paul Atreides]]. #books", "hobbies"),
    ("Paul Atreides", "Paul Atreides is the protagonist of Dune, heir of House Atreides, who becomes the Fremen leader Muad'Dib. #books", "hobbies"),
    ("Arrakis", "Arrakis is the desert planet in Dune, the only source of the spice melange, home of the Fremen and giant sandworms. #books", "hobbies"),
    ("Reading list", "Books to read next: Project Hail Mary, The Name of the Wind, Neuromancer. #books", "hobbies"),
    ("Minecraft server", "I play on a Minecraft survival server with friends on weekends; building a big castle base. #games", "hobbies"),
    ("Film photography", "Shooting film photography with a used Canon AE-1 camera. Favorite film stock: Portra 400. #photography", "hobbies"),
    # projects
    ("Moonstem", "Moonstem is my AI memory network project: Python and SQLite, notes linked into a web that clusters itself. #coding", "projects"),
    ("Moonstem clusters", "Moonstem uses Louvain community detection to group notes into clusters and finds bridge notes. Part of [[Moonstem]]. #coding", "projects"),
    ("Personal website", "Building a personal website with HTML, CSS and JavaScript to show my photography and projects. #coding", "projects"),
    ("Learning Python", "Learning Python: comfortable with lists, dicts, functions and classes; next is testing and SQL. #coding", "projects"),
    # writing (real-life facts about writing; the lore lives in the 'varn' universe)
    ("Novel project", "Writing a fantasy novel set in the world of Varn. Goal: first draft of 3 chapters by winter break. #writing", "writing"),
    ("Writing routine", "I write on Sunday afternoons for 2 hours at the library. #writing", "writing"),
    ("Writing contest", "Short story contest at school, deadline Dec 15, max 3000 words. #writing", "writing"),
    # people, money, life
    ("Sam", "Sam is my best friend since 7th grade. Sam also plays guitar; we jam together on Fridays.", None),
    ("Mom's birthday", "Mom's birthday is March 3. She likes gardening and dark chocolate.", None),
    ("Bakery job", "Part-time job at the bakery: Saturday afternoons and Sunday mornings, 12 hours a week.", None),
    ("Laptop savings", "Saving money from the bakery job for a new laptop, about $900. Have $420 so far.", None),
    ("Driving permit", "Driver's permit test scheduled for Dec 8. Need 50 practice hours logged.", None),
    ("College plans", "Thinking about majoring in computer science or biology in college. Interested in bioinformatics.", None),
]

VARN = [
    ("Varn", "Varn is a frozen continent ruled by the Ember Throne. Magic comes from [[Storm-glass]]."),
    ("King Aldric", "King Aldric of Varn, age 40, rules from the Ember Throne in the capital [[Halveth]]. He fears the storm-glass mages."),
    ("Storm-glass", "Storm-glass is crystal that traps lightning. Mages draw power from it, but it slowly freezes their blood."),
    ("Halveth", "Halveth is the capital city of Varn, built inside a dead volcano to stay warm."),
    ("Mira", "Mira is the main character of my novel: a young storm-glass mage hiding from [[King Aldric]]."),
]

# (question, title that must come back, universe)
QUESTIONS = [
    ("how do cells make energy", "Cellular respiration", "real"),
    ("what's on my biology test", "Biology test", "real"),
    ("what are mitochondria for", "Mitochondria", "real"),
    ("what started world war one", "WW1 causes", "real"),
    ("what happened to germany after the war", "Treaty of Versailles", "real"),
    ("when is my history essay due", "History essay", "real"),
    ("how does the quadratic formula go", "Quadratic formula", "real"),
    ("who is the main character of the book my english essay is about", "Paul Atreides", "real"),
    ("what is the spice", "Arrakis", "real"),
    ("what does Ms Chen want in essays", "English teacher", "real"),
    ("what grammar am I struggling with in spanish", "Spanish class", "real"),
    ("what days do I lift", "Gym routine", "real"),
    ("what time do I go to bed", "Sleep schedule", "real"),
    ("what am I allergic to", "Allergies", "real"),
    ("what do I eat for breakfast", "Breakfast", "real"),
    ("how do I study best", "Study habits", "real"),
    ("what chords do I know", "Guitar", "real"),
    ("who do I play guitar with", "Sam", "real"),
    ("which camera do I shoot with", "Film photography", "real"),
    ("what books should I read next", "Reading list", "real"),
    ("what is my coding project", "Moonstem", "real"),
    ("when do I work at the bakery", "Bakery job", "real"),
    ("how much have I saved for the laptop", "Laptop savings", "real"),
    ("when is mom's birthday", "Mom's birthday", "real"),
    ("what might I major in", "College plans", "real"),
    ("when is the writing contest deadline", "Writing contest", "real"),
    ("what's the capital of Varn", "Halveth", "varn"),
    ("who rules Varn", "King Aldric", "varn"),
    ("who is the main character of my novel", "Mira", "varn"),
    ("how does magic work", "Storm-glass", "varn"),
]

# Questions the memory has no answer to: recall should come back empty.
UNKNOWN = [
    ("quantum entanglement experiment results", "real"),
    ("what is my dog's name", "real"),
    ("what's the dragon's name", "varn"),
    # everyday questions people ask an assistant that the memory has nothing to say about
    ("what's the capital of australia", "real"),
    ("explain how recursion works", "real"),
    ("how do I fix a flat bike tire", "real"),
    ("what's the weather going to be tomorrow", "real"),
    ("who won the super bowl last year", "real"),
    ("what is my blood type", "real"),
    ("where did I go on vacation last summer", "real"),
    ("what car do I drive", "real"),
    ("write a haiku about autumn leaves", "real"),
    ("convert 5 kilometers to miles", "real"),
    ("what's a good pasta recipe for dinner", "real"),
    ("how do black holes form", "real"),
    ("fix this typescript error: cannot find module", "real"),
    ("what's my sister's favorite movie", "real"),
    ("how many moons does the dragon queen have", "varn"),
]


def build(vault):
    """Load the eval memory into a vault and consolidate it."""
    vault.create_universe("varn", description="Fantasy world for my novel")
    for title, body, space in REAL:
        vault.remember(title, body, space=space)
    for title, body in VARN:
        vault.remember(title, body, universe="varn")
    vault.consolidate()
    return vault

# Held-out set: written AFTER tuning the hook threshold and never used for tuning, to check the
# chosen setting generalises (isn't overfit to the questions above).
HELDOUT_QUESTIONS = [
    ("remind me what's covered on the bio exam", "Biology test", "real"),
    ("what powers the cell", "Mitochondria", "real"),
    ("how do plants make food from sunlight", "Photosynthesis", "real"),
    ("what's the deal with alleles", "Genes and alleles", "real"),
    ("which treaty ended ww1", "Treaty of Versailles", "real"),
    ("what's the formula for right triangles", "Pythagorean theorem", "real"),
    ("which pages are the algebra homework", "Math homework", "real"),
    ("what words are on the english vocab quiz", "Vocabulary list", "real"),
    ("how far do I run on weekends", "Running", "real"),
    ("how much protein do I aim for", "Protein goal", "real"),
    ("why can't I have coffee late", "Coffee", "real"),
    ("which songs am I practicing", "Guitar songs", "real"),
    ("what am I building in minecraft", "Minecraft server", "real"),
    ("what does my personal site show", "Personal website", "real"),
    ("when is my driving test", "Driving permit", "real"),
    ("what does mom like as gifts", "Mom's birthday", "real"),
    ("in Varn, what is the Ember Throne", "King Aldric", "varn"),
    ("in Varn, what happens to mages who use storm-glass", "Storm-glass", "varn"),
]
HELDOUT_UNKNOWN = [
    ("how do I center a div in css", "real"),
    ("what year did the roman empire fall", "real"),
    ("recommend a good podcast", "real"),
    ("what's 15 percent of 80", "real"),
    ("how do airplanes stay in the air", "real"),
    ("translate hello into japanese", "real"),
    ("what's my favorite color", "real"),
    ("how old is my grandma", "real"),
    ("summarize the plot of hamlet", "real"),
    ("in Varn, what currency do people use", "varn"),
]
