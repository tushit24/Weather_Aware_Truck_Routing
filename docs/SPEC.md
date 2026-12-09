Build a React + Django web app that helps a truck driver choose the safest route based on weather, 
load weight, and travel time. 
Requirements 
The user enters: 
• Origin & destination 
• Departure date/time 
• Load weight 
The app should: 
• Generate 3 route options using a routing API. 
• Sample weather every 10 / 25 / 50 miles, using the truck's estimated arrival time at each 
checkpoint. 
• Calculate weather risk using the provided risk/load rules. 
• Recommend the best route, balancing weather risk and travel time. 
• Show all routes, checkpoints, risk levels, ETAs, and route summaries on a map. 
• Show a weather heatmap along the trip corridor with a 0–48 hour forecast slider. 
You may use third-party APIs for routing, geocoding, and weather. You do not need to build a routing 
engine. 
Risk Rules 
Use these thresholds to classify weather at each checkpoint: 
Condition 
Low 
Moderate 
High 
Wind 
<25 mph 25–34 
35–44 
Severe No Travel 
Rain 
45–54 
≥55 mph 
<0.10 in/hr 0.10–0.25 0.25–0.50 0.50–1.00 >1.00 
Snow 
<0.5 in/hr 
0.5–1.0 
1.0–2.0 
2.0–3.0 
>3.0 
Load rules: 
• ≥55 mph → No Travel for any load 
• 45–54 mph + >30,000 lb → No Travel 
• 35–44 mph + >40,000 lb → Severe 
Route Recommendation 
Prefer: 
1. Fewest Severe miles 
2. Fewest High miles 
3. Lowest average risk 
4. Shortest travel times 
Deliverables 
• GitHub repository 
• Hosted application 
• 5–10 min Loom walkthrough 
Evaluation 
40% Routes, Weather, risk & recommendation logic 
40% UI, map & heatmap smoothness and performance 
15% Code quality 
5% Documentation & walkthrough 
Prioritize correctness and clarity over extra features.

Core logic to get exactly right

Risk levels: Low=0, Moderate=1, High=2, Severe=3, No Travel=4.

Per-condition thresholds (half-open intervals to settle the shared boundaries):

Wind: <25 Low, <35 Moderate, <45 High, <55 Severe, ≥55 No Travel
Rain (in/hr): <0.10 Low, <0.25 Moderate, <0.50 High, ≤1.00 Severe, >1.00 No Travel
Snow (in/hr): <0.5 Low, <1.0 Moderate, <2.0 High, ≤3.0 Severe, >3.0 No Travel

Load rules:

Wind ≥55 → No Travel for any load.
Wind 45–54 and weight >30,000 lb → No Travel.
Wind 35–44 and weight >40,000 lb → at least Severe.

Checkpoint risk is the max across wind, rain and snow after load adjustments.

Mileage: each checkpoint owns the miles halfway to its neighbors. Severe miles, High miles and average risk are mile-weighted.

Recommendation: sort by the tuple (no_travel_miles, severe_miles, high_miles, avg_risk, duration), lowest first. Putting No Travel first is my assumption, since it's worse than Severe. Document it.

Sampling interval: the brief says 10 / 25 / 50 miles. I'd offer a dropdown with an "Auto" default (≤100 mi → 10, ≤500 mi → 25, else 50).

ETA: cumulative distance along the geometry, converted to time using Mapbox's duration annotations, plus departure time. Weather at a checkpoint is interpolated between the two bracketing hourly forecasts at its ETA.

Heatmap: build a corridor grid around all routes (samples every ~25 mi plus ±15 mi lateral offsets, capped around 200 points). Fetch 49 hourly frames in a few batched Open-Meteo calls. Return one compact payload so the slider needs no network calls.