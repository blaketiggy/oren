# Oren Project Roadmap

A central place to track ideas, next steps, and the future vision for the Oren project.

## Infrastructure & Deployment

-   **Migrate to PostgreSQL:** Transition the database from the current setup to a more robust PostgreSQL instance.
    -   This will involve setting up a PostgreSQL server, updating database connection strings, migrating existing data, and ensuring SQLAlchemy models are compatible.

-   **Deploy with Coolify & VPS:** Deploy the application using Coolify and ensure it's accessible via VPS for security.
    -   This includes setting up the project on a Coolify instance and configuring network access.

-   **Add Custom Domain:** Configure a custom domain name for the application.
    -   This involves DNS configuration and setting up the web server to handle requests for the domain, including SSL/TLS.

## Frontend & UI

-   **Update Home Page:** Revamp the home page layout and copy to be more engaging and informative.

-   **Refine "Create" Flow:** Update the item creation process based on the latest screenshots and mockups.
    -   This will impact `templates/create.html`, `static/js/create.js`, and the backend logic that handles the form.

-   **Complete DaisyUI Migration:** Ensure all pages and components are fully migrated to DaisyUI with the pastel theme, removing any remaining legacy or inline styles for a consistent user experience. [[memory:5531778]] [[memory:5592138]]

## Backend

-   **Separate Templates from Logic:** Continue the work of separating application logic from the presentation layer (HTML templates) to improve maintainability and scalability. [[memory:5592138]]

-   **Separate "Get Links from YouTube Video" Micro-App:** Extract the YouTube video link extraction functionality into its own self-contained module. This is the first step in separating all "micro-apps" from the main `app.py` file to improve modularity.

## Simplification & Modularization

-   **Adopt Application Factory Pattern:** Refactor the application to use the `create_app()` factory pattern. This will improve testing and configuration management by moving the Flask app initialization into a dedicated function.

-   **Use Blueprints for Routes:** Break down the monolithic `app.py` by organizing routes into separate files using Flask Blueprints. This will make the codebase more maintainable.
    -   `app/auth.py`: User registration, login, logout, password reset.
    -   `app/collections.py`: Creating, editing, and managing collections.
    -   `app/public.py`: Public-facing user profiles and collection pages.
    -   `app/api.py`: AJAX/HTMX endpoints for analysis and dynamic content.

-   **Separate Services & Business Logic:** Move logic for interacting with external APIs and services into dedicated modules.
    -   `app/services/youtube.py`: YouTube transcript functionality.
    -   `app/services/ai.py`: OpenAI and Perplexity AI integrations.
    -   `app/services/notifications.py`: Email sending logic.

-   **Abstract the Database Layer:** Move all database-related classes and functions (`PostgresDB`, `CollectionDB`) into a dedicated `app/database.py` module. After the PostgreSQL migration is complete, the legacy SQLite code can be removed.
