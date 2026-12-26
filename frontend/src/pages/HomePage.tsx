import { useEffect } from "react";

import { Card } from "../components/Card";

export function HomePage() {
  useEffect(() => {
    document.title = "Meal Planner";
  }, []);

  return (
    <Card title="Welcome to Meal Planner">
      <p>You are signed in and ready to plan meals and keep your recipes in one place.</p>
    </Card>
  );
}
