from dataclasses import dataclass

from app.shared.schemas import Diet


@dataclass(frozen=True)
class SampleRecipe:
    title: str
    instructions: str
    ingredients: tuple[tuple[str, str | None], ...]
    dietary_tags: frozenset[Diet]
    total_minutes: int | None


_ALL_DIETS = frozenset(Diet)

SAMPLE_RECIPES: tuple[SampleRecipe, ...] = (
    SampleRecipe(
        title="Mediterranean Zucchini, Tomato & Spinach Skillet",
        instructions=(
            "Heat olive oil in a large skillet over medium heat.\n"
            "Add sliced garlic and cook for 30 seconds until fragrant.\n"
            "Add chopped zucchini and halved cherry tomatoes; saute for 6 minutes.\n"
            "Stir in baby spinach, dried oregano, salt, and black pepper until wilted.\n"
            "Finish with fresh lemon juice and serve warm."
        ),
        ingredients=(
            ("zucchini", "2 medium"),
            ("cherry tomatoes", "200 g"),
            ("baby spinach", "100 g"),
            ("garlic", "2 cloves"),
            ("olive oil", "2 tbsp"),
            ("dried oregano", "1 tsp"),
            ("lemon juice", "1 tbsp"),
            ("salt", "1/2 tsp"),
            ("black pepper", "1/4 tsp"),
        ),
        dietary_tags=_ALL_DIETS,
        total_minutes=15,
    ),
    SampleRecipe(
        title="Garlic Herb Roasted Cauliflower & Mushroom Bowl",
        instructions=(
            "Preheat the oven to 200 C (400 F).\n"
            "Toss cauliflower florets and sliced mushrooms with olive oil, garlic, thyme, "
            "smoked paprika, salt, and black pepper.\n"
            "Spread evenly on a baking sheet and roast for 22 minutes until browned.\n"
            "Finish with fresh lemon zest and serve immediately."
        ),
        ingredients=(
            ("cauliflower", "1 small head"),
            ("cremini mushrooms", "200 g"),
            ("olive oil", "2 tbsp"),
            ("garlic", "3 cloves"),
            ("fresh thyme", "1 tbsp"),
            ("smoked paprika", "1 tsp"),
            ("lemon zest", "1 tsp"),
            ("salt", "1/2 tsp"),
            ("black pepper", "1/4 tsp"),
        ),
        dietary_tags=_ALL_DIETS,
        total_minutes=30,
    ),
    SampleRecipe(
        title="Tomato, Cheese & Herb Toasted Bread",
        instructions=(
            "Preheat the broiler or oven to 200 C (400 F).\n"
            "Brush bread slices with olive oil and rub lightly with cut garlic.\n"
            "Top with sliced ripe tomatoes and grated cheddar cheese.\n"
            "Bake for 6 minutes until the cheese is melted and bubbling.\n"
            "Scatter with torn basil, salt, and black pepper before serving."
        ),
        ingredients=(
            ("tomato", "2 medium"),
            ("cheddar cheese", "100 g"),
            ("bread", "4 slices"),
            ("garlic", "1 clove"),
            ("olive oil", "1 tbsp"),
            ("fresh basil", "6 leaves"),
            ("salt", "1/4 tsp"),
            ("black pepper", "1/4 tsp"),
        ),
        dietary_tags=frozenset({Diet.VEGETARIAN, Diet.PESCATARIAN, Diet.NUT_FREE, Diet.HALAL}),
        total_minutes=12,
    ),
    SampleRecipe(
        title="Warm Caprese Open-Faced Toast",
        instructions=(
            "Toast the sourdough bread slices until golden.\n"
            "Arrange sliced mozzarella cheese and halved cherry tomatoes on top.\n"
            "Drizzle with olive oil and balsamic vinegar.\n"
            "Season with black pepper and garnish with fresh basil leaves."
        ),
        ingredients=(
            ("cherry tomatoes", "150 g"),
            ("mozzarella cheese", "125 g"),
            ("sourdough bread", "2 thick slices"),
            ("olive oil", "1 tbsp"),
            ("balsamic vinegar", "1 tsp"),
            ("fresh basil", "8 leaves"),
            ("black pepper", "1/4 tsp"),
        ),
        dietary_tags=frozenset({Diet.VEGETARIAN, Diet.PESCATARIAN, Diet.NUT_FREE, Diet.HALAL}),
        total_minutes=10,
    ),
    SampleRecipe(
        title="Classic Creamy Tomato Pasta",
        instructions=(
            "Cook pasta in salted boiling water until al dente, then drain.\n"
            "In a skillet, gently cook minced garlic in olive oil for 1 minute.\n"
            "Pour in crushed tomatoes and simmer for 8 minutes.\n"
            "Stir in heavy cream and parmesan cheese until smooth.\n"
            "Toss the pasta in the sauce and top with fresh basil."
        ),
        ingredients=(
            ("pasta", "200 g"),
            ("crushed tomatoes", "400 g"),
            ("garlic", "2 cloves"),
            ("olive oil", "1 tbsp"),
            ("heavy cream", "80 ml"),
            ("parmesan cheese", "40 g"),
            ("fresh basil", "6 leaves"),
            ("salt", "1/2 tsp"),
        ),
        dietary_tags=frozenset({Diet.VEGETARIAN, Diet.PESCATARIAN, Diet.NUT_FREE, Diet.HALAL}),
        total_minutes=20,
    ),
    SampleRecipe(
        title="Lemon Garlic Salmon & Asparagus",
        instructions=(
            "Preheat the oven to 200 C (400 F).\n"
            "Place salmon fillets and trimmed asparagus on a lined baking tray.\n"
            "Drizzle with olive oil and lemon juice; top with garlic, salt, and pepper.\n"
            "Bake for 14 minutes until the salmon flakes easily.\n"
            "Sprinkle with chopped fresh dill and serve."
        ),
        ingredients=(
            ("salmon fillet", "2 fillets"),
            ("asparagus", "200 g"),
            ("lemon", "1"),
            ("garlic", "2 cloves"),
            ("olive oil", "1 tbsp"),
            ("fresh dill", "1 tbsp"),
            ("salt", "1/2 tsp"),
            ("black pepper", "1/4 tsp"),
        ),
        dietary_tags=frozenset(
            {
                Diet.PESCATARIAN,
                Diet.GLUTEN_FREE,
                Diet.DAIRY_FREE,
                Diet.NUT_FREE,
                Diet.HALAL,
                Diet.KOSHER,
                Diet.LOW_CARB,
            }
        ),
        total_minutes=20,
    ),
    SampleRecipe(
        title="Spiced Chickpea & Coconut Rice Bowl",
        instructions=(
            "Rinse basmati rice and cook according to package directions.\n"
            "Cook minced garlic and curry powder in olive oil for 1 minute.\n"
            "Stir in chickpeas, tomato paste, and coconut milk; simmer 10 minutes.\n"
            "Fold in baby spinach until wilted and season with salt.\n"
            "Serve the spiced chickpeas over warm rice."
        ),
        ingredients=(
            ("chickpeas", "400 g"),
            ("coconut milk", "200 ml"),
            ("basmati rice", "150 g"),
            ("tomato paste", "1 tbsp"),
            ("curry powder", "1 tsp"),
            ("garlic", "2 cloves"),
            ("baby spinach", "80 g"),
            ("olive oil", "1 tbsp"),
            ("salt", "1/2 tsp"),
        ),
        dietary_tags=frozenset(
            {
                Diet.VEGETARIAN,
                Diet.VEGAN,
                Diet.PESCATARIAN,
                Diet.GLUTEN_FREE,
                Diet.DAIRY_FREE,
                Diet.NUT_FREE,
                Diet.HALAL,
                Diet.KOSHER,
            }
        ),
        total_minutes=25,
    ),
    SampleRecipe(
        title="Hearty Red Lentil & Tomato Soup",
        instructions=(
            "Saute diced onion and carrots in olive oil for 5 minutes.\n"
            "Add garlic and ground cumin and cook for 1 minute.\n"
            "Stir in rinsed red lentils, diced tomatoes, and vegetable broth.\n"
            "Simmer gently for 20 minutes until the lentils are tender.\n"
            "Season with salt and serve hot."
        ),
        ingredients=(
            ("red lentils", "150 g"),
            ("diced tomatoes", "400 g"),
            ("onion", "1 small"),
            ("carrots", "2 medium"),
            ("garlic", "2 cloves"),
            ("ground cumin", "1 tsp"),
            ("vegetable broth", "600 ml"),
            ("olive oil", "1 tbsp"),
            ("salt", "1/2 tsp"),
        ),
        dietary_tags=frozenset(
            {
                Diet.VEGETARIAN,
                Diet.VEGAN,
                Diet.PESCATARIAN,
                Diet.GLUTEN_FREE,
                Diet.DAIRY_FREE,
                Diet.NUT_FREE,
                Diet.HALAL,
                Diet.KOSHER,
            }
        ),
        total_minutes=30,
    ),
    SampleRecipe(
        title="Herb-Roasted Chicken & Broccoli",
        instructions=(
            "Preheat the oven to 200 C (400 F).\n"
            "Coat chicken breasts and broccoli florets with olive oil, garlic, "
            "paprika, salt, and black pepper.\n"
            "Roast for 22 minutes until the chicken is cooked through.\n"
            "Drizzle with fresh lemon juice before serving."
        ),
        ingredients=(
            ("chicken breast", "300 g"),
            ("broccoli", "250 g"),
            ("olive oil", "2 tbsp"),
            ("garlic", "2 cloves"),
            ("paprika", "1 tsp"),
            ("lemon juice", "1 tbsp"),
            ("salt", "1/2 tsp"),
            ("black pepper", "1/4 tsp"),
        ),
        dietary_tags=frozenset(
            {
                Diet.GLUTEN_FREE,
                Diet.DAIRY_FREE,
                Diet.NUT_FREE,
                Diet.HALAL,
                Diet.KOSHER,
                Diet.LOW_CARB,
            }
        ),
        total_minutes=30,
    ),
    SampleRecipe(
        title="Spinach & Cheddar Breakfast Omelette",
        instructions=(
            "Whisk eggs with salt and black pepper in a bowl.\n"
            "Melt butter in a non-stick skillet over medium-low heat.\n"
            "Pour in the eggs and cook gently until almost set.\n"
            "Add baby spinach, shredded cheddar cheese, and chives on one half.\n"
            "Fold the omelette over and cook 1 minute until the cheese melts."
        ),
        ingredients=(
            ("eggs", "4 large"),
            ("cheddar cheese", "60 g"),
            ("baby spinach", "60 g"),
            ("butter", "1 tbsp"),
            ("fresh chives", "1 tbsp"),
            ("salt", "1/4 tsp"),
            ("black pepper", "1/4 tsp"),
        ),
        dietary_tags=frozenset(
            {
                Diet.VEGETARIAN,
                Diet.PESCATARIAN,
                Diet.GLUTEN_FREE,
                Diet.NUT_FREE,
                Diet.HALAL,
                Diet.KOSHER,
                Diet.LOW_CARB,
            }
        ),
        total_minutes=10,
    ),
)
