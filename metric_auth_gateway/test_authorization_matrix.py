
import requests

URL = "http://localhost:8090/query"

users = {
    "admin": "user:admin",
    "analyst": "user:alice",
    "manager": "user:maria",
    "viewer": "user:bob"
}

metrics = {
    "orders.total_revenue": ["admin", "analyst", "manager"],
    "orders.total_orders": ["admin", "analyst", "manager", "viewer"],
    "orders.total_quantity": ["admin", "analyst", "manager", "viewer"],
    "orders.unique_customers": ["admin", "manager"],
    "orders.average_order_value": ["admin", "analyst", "manager"]
}

passed = 0
failed = 0

print("\nCANONICAL METRICS AUTHORIZATION TEST")
print("=" * 75)

for role, user in users.items():
    for metric, allowed_roles in metrics.items():

        expected = role in allowed_roles

        payload = {
            "user": user,
            "role": role,
            "metric": metric,
            "department": "Sales",
            "metric_department": "Sales"
        }

        try:
            response = requests.post(
                URL,
                json=payload,
                timeout=90
            )

            actual = response.status_code == 200

            if actual == expected:
                status = "PASS"
                passed += 1
            else:
                status = "FAIL"
                failed += 1

            decision = "ALLOW" if actual else "DENY"

            print(
                f"{status:5} | {role:8} | "
                f"{metric:32} | {decision}"
            )

            if status == "FAIL":
                print("       Response:", response.text)

        except requests.RequestException as error:
            failed += 1
            print(f"FAIL  | {role:8} | {metric:32} | ERROR")
            print("       ", error)

print("=" * 75)
print(f"TOTAL TESTS : {passed + failed}")
print(f"PASSED      : {passed}")
print(f"FAILED      : {failed}")

if failed == 0:
    print("\nALL AUTHORIZATION TESTS PASSED!")
else:
    print("\nSOME AUTHORIZATION TESTS FAILED.")
