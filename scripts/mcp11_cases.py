"""Fixed business assignments for MCP-06/07 replay. No runtime intent classifier."""
ASSIGNMENTS = {
    "orders": (1,2,3,4,5,6,7,8,9,59,62,63,64,89),
    "production": (15,16,17,18,19,20,21,22,41,42,49,50,57,60,76,77,79,80),
    "maintenance": (10,11,12,13,14,55,71,72),
    "quality": (38,39,40,51,52,61,65,66,67,69,75,81,84,85,90),
    "materials": (24,27,53,54,56,68,78,86),
    "modeling": (25,26,28,29,30,34,35,46,47,48,70,73,87,88),
    "engineering": (23,31,32,33,36,37,43,44,45,58,74,82,83),
}
CASE_ROLE = {number:role for role,numbers in ASSIGNMENTS.items() for number in numbers}
