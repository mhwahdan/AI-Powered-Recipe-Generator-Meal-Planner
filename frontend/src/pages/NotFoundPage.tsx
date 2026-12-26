import { useEffect } from "react";
import { Link } from "react-router";

import { Card } from "../components/Card";

export function NotFoundPage() {
  useEffect(() => {
    document.title = "Page not found - Meal Planner";
  }, []);

  return (
    <Card title="Page not found">
      <p>The page you are looking for doesn&apos;t exist.</p>
      <p>
        <Link to="/">Go back home</Link>
      </p>
    </Card>
  );
}
