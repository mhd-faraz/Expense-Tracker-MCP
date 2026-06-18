from fastmcp import FastMCP
import os
import aiosqlite
import tempfile
from datetime import datetime, timedelta
import json
from collections import defaultdict
from statistics import mean, median

# Use temporary directory which should be writable
TEMP_DIR = tempfile.gettempdir()
DB_PATH = os.path.join(TEMP_DIR, "expenses.db")
CATEGORIES_PATH = os.path.join(os.path.dirname(__file__), "categories.json")

print(f"Database path: {DB_PATH}")

mcp = FastMCP("ExpenseTracker")

def init_db():
    """Initialize database with enhanced schema for budgets, recurring expenses, and goals"""
    try:
        import sqlite3
        with sqlite3.connect(DB_PATH) as c:
            c.execute("PRAGMA journal_mode=WAL")
            
            # Expenses table
            c.execute("""
                CREATE TABLE IF NOT EXISTS expenses(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    subcategory TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Monthly budgets table
            c.execute("""
                CREATE TABLE IF NOT EXISTS budgets(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    amount REAL NOT NULL,
                    month TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(category, month)
                )
            """)
            
            # Recurring expenses table (for subscriptions, rent, etc.)
            c.execute("""
                CREATE TABLE IF NOT EXISTS recurring_expenses(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    frequency TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Savings goals table
            c.execute("""
                CREATE TABLE IF NOT EXISTS savings_goals(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    goal_name TEXT NOT NULL,
                    target_amount REAL NOT NULL,
                    current_amount REAL DEFAULT 0,
                    deadline TEXT NOT NULL,
                    category TEXT DEFAULT 'Savings',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Test write access
            c.execute("INSERT OR IGNORE INTO expenses(date, amount, category) VALUES ('2000-01-01', 0, 'test')")
            c.execute("DELETE FROM expenses WHERE category = 'test'")
            print("✅ Database initialized with all tables - write access confirmed")
    except Exception as e:
        print(f"❌ Database initialization error: {e}")
        raise

# Initialize database synchronously at module load
init_db()


# ==================== BASIC TOOLS ====================

@mcp.tool()
async def add_expense(date, amount, category, subcategory="", note=""):
    '''Add a new expense entry to the database.'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            cur = await c.execute(
                "INSERT INTO expenses(date, amount, category, subcategory, note) VALUES (?,?,?,?,?)",
                (date, amount, category, subcategory, note)
            )
            expense_id = cur.lastrowid
            await c.commit()
            return {"status": "success", "id": expense_id, "message": "✅ Expense added successfully"}
    except Exception as e:
        if "readonly" in str(e).lower():
            return {"status": "error", "message": "Database is in read-only mode. Check file permissions."}
        return {"status": "error", "message": f"Database error: {str(e)}"}

    
@mcp.tool()
async def list_expenses(start_date, end_date):
    '''List expense entries within an inclusive date range.'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            cur = await c.execute(
                """
                SELECT id, date, amount, category, subcategory, note
                FROM expenses
                WHERE date BETWEEN ? AND ?
                ORDER BY date DESC, id DESC
                """,
                (start_date, end_date)
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in await cur.fetchall()]
    except Exception as e:
        return {"status": "error", "message": f"Error listing expenses: {str(e)}"}


@mcp.tool()
async def summarize(start_date, end_date, category=None):
    '''Summarize expenses by category within an inclusive date range.'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            query = """
                SELECT category, SUM(amount) AS total_amount, COUNT(*) as count
                FROM expenses
                WHERE date BETWEEN ? AND ?
            """
            params = [start_date, end_date]

            if category:
                query += " AND category = ?"
                params.append(category)

            query += " GROUP BY category ORDER BY total_amount DESC"

            cur = await c.execute(query, params)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in await cur.fetchall()]
    except Exception as e:
        return {"status": "error", "message": f"Error summarizing expenses: {str(e)}"}


# ==================== BUDGET MANAGEMENT TOOLS ====================

@mcp.tool()
async def set_budget(category, amount, month=None):
    '''Set or update monthly budget for a specific category.
    Example: set_budget("Food & Dining", 5000, "2025-01") or use current month if not specified.'''
    try:
        if not month:
            month = datetime.now().strftime("%Y-%m")
        
        async with aiosqlite.connect(DB_PATH) as c:
            # Try update first
            cur = await c.execute(
                "SELECT id FROM budgets WHERE category = ? AND month = ?",
                (category, month)
            )
            existing = await cur.fetchone()
            
            if existing:
                await c.execute(
                    "UPDATE budgets SET amount = ? WHERE category = ? AND month = ?",
                    (amount, category, month)
                )
                msg = f"✅ Updated budget for {category}: ₹{amount} for {month}"
            else:
                await c.execute(
                    "INSERT INTO budgets(category, amount, month) VALUES (?,?,?)",
                    (category, amount, month)
                )
                msg = f"✅ Created budget for {category}: ₹{amount} for {month}"
            
            await c.commit()
            return {"status": "success", "message": msg}
    except Exception as e:
        return {"status": "error", "message": f"Budget error: {str(e)}"}


@mcp.tool()
async def check_budget_status(month=None):
    '''Check budget status for all categories - see how much you've spent vs budget.'''
    try:
        if not month:
            month = datetime.now().strftime("%Y-%m")
        
        async with aiosqlite.connect(DB_PATH) as c:
            # Get budgets
            cur = await c.execute(
                "SELECT category, amount FROM budgets WHERE month = ?",
                (month,)
            )
            budgets = {row[0]: row[1] for row in await cur.fetchall()}
            
            # Get actual spending
            start_date = f"{month}-01"
            # Calculate last day of month
            first_day = datetime.strptime(start_date, "%Y-%m-%d")
            next_month = first_day + timedelta(days=32)
            last_day = (next_month.replace(day=1) - timedelta(days=1)).strftime("%Y-%m-%d")
            
            cur = await c.execute(
                """
                SELECT category, SUM(amount) as spent
                FROM expenses
                WHERE date BETWEEN ? AND ?
                GROUP BY category
                """,
                (start_date, last_day)
            )
            spending = {row[0]: row[1] for row in await cur.fetchall()}
            
            # Generate report
            report = []
            for category, budget_amount in budgets.items():
                spent = spending.get(category, 0)
                remaining = budget_amount - spent
                percentage = (spent / budget_amount * 100) if budget_amount > 0 else 0
                status = "🔴 OVER" if spent > budget_amount else "🟡 CAUTION" if percentage > 80 else "🟢 OK"
                
                report.append({
                    "category": category,
                    "budget": budget_amount,
                    "spent": spent,
                    "remaining": remaining,
                    "usage_percentage": round(percentage, 2),
                    "status": status
                })
            
            return {
                "month": month,
                "budget_summary": sorted(report, key=lambda x: x['usage_percentage'], reverse=True)
            }
    except Exception as e:
        return {"status": "error", "message": f"Error checking budget: {str(e)}"}


# ==================== ANALYTICS & TRENDS ====================

@mcp.tool()
async def get_spending_trends(days=30):
    '''Get weekly spending trends for the last N days to spot patterns.'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            end_date = datetime.now()
            start_date = end_date - timedelta(days=days)
            
            cur = await c.execute(
                """
                SELECT 
                    strftime('%Y-W%W', date) as week,
                    category,
                    SUM(amount) as weekly_total
                FROM expenses
                WHERE date BETWEEN ? AND ?
                GROUP BY week, category
                ORDER BY week DESC
                """,
                (start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d"))
            )
            
            rows = await cur.fetchall()
            
            # Organize by week
            trends = defaultdict(lambda: defaultdict(float))
            for week, category, amount in rows:
                trends[week][category] = amount
            
            # Calculate total per week
            weekly_totals = {}
            for week, categories in trends.items():
                weekly_totals[week] = sum(categories.values())
            
            return {
                "period_days": days,
                "trends": dict(trends),
                "weekly_totals": weekly_totals,
                "avg_weekly_spend": round(mean(weekly_totals.values()), 2) if weekly_totals else 0
            }
    except Exception as e:
        return {"status": "error", "message": f"Error analyzing trends: {str(e)}"}


@mcp.tool()
async def get_expense_analytics(start_date, end_date):
    '''Get detailed analytics - highest spending day, average per category, top expenses, etc.'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            # Get all expenses in range
            cur = await c.execute(
                """
                SELECT date, amount, category
                FROM expenses
                WHERE date BETWEEN ? AND ?
                ORDER BY amount DESC
                """,
                (start_date, end_date)
            )
            rows = await cur.fetchall()
            
            if not rows:
                return {"status": "no_data", "message": "No expenses found in this period"}
            
            # Parse data
            expenses_by_date = defaultdict(float)
            expenses_by_category = defaultdict(list)
            all_amounts = []
            
            for date, amount, category in rows:
                expenses_by_date[date] += amount
                expenses_by_category[category].append(amount)
                all_amounts.append(amount)
            
            # Calculate analytics
            total_spent = sum(all_amounts)
            highest_day = max(expenses_by_date.items(), key=lambda x: x[1]) if expenses_by_date else (None, 0)
            
            category_stats = {}
            for category, amounts in expenses_by_category.items():
                category_stats[category] = {
                    "total": round(sum(amounts), 2),
                    "count": len(amounts),
                    "average": round(mean(amounts), 2),
                    "median": round(median(amounts), 2),
                    "highest": round(max(amounts), 2),
                    "lowest": round(min(amounts), 2)
                }
            
            return {
                "total_spent": round(total_spent, 2),
                "transaction_count": len(rows),
                "daily_average": round(total_spent / len(expenses_by_date), 2) if expenses_by_date else 0,
                "overall_average": round(mean(all_amounts), 2),
                "overall_median": round(median(all_amounts), 2),
                "highest_single_expense": round(max(all_amounts), 2),
                "lowest_single_expense": round(min(all_amounts), 2),
                "highest_spending_day": {"date": highest_day[0], "amount": highest_day[1]},
                "category_breakdown": category_stats,
                "top_3_categories": sorted(
                    [(cat, stats["total"]) for cat, stats in category_stats.items()],
                    key=lambda x: x[1],
                    reverse=True
                )[:3]
            }
    except Exception as e:
        return {"status": "error", "message": f"Error in analytics: {str(e)}"}


# ==================== RECURRING EXPENSES ====================

@mcp.tool()
async def add_recurring_expense(name, amount, category, frequency, start_date, end_date=None):
    '''Add recurring expense (subscription, rent, insurance, etc.)
    Frequency: "daily", "weekly", "monthly", "yearly"'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            await c.execute(
                """INSERT INTO recurring_expenses
                (name, amount, category, frequency, start_date, end_date)
                VALUES (?,?,?,?,?,?)""",
                (name, amount, category, frequency, start_date, end_date)
            )
            await c.commit()
            return {
                "status": "success",
                "message": f"✅ Added recurring: {name} - ₹{amount}/{frequency}"
            }
    except Exception as e:
        return {"status": "error", "message": f"Error adding recurring: {str(e)}"}


@mcp.tool()
async def list_recurring_expenses():
    '''List all active recurring expenses (bills, subscriptions, etc.)'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            cur = await c.execute(
                """
                SELECT id, name, amount, category, frequency, start_date, end_date
                FROM recurring_expenses
                WHERE end_date IS NULL OR end_date >= date('now')
                ORDER BY amount DESC
                """
            )
            cols = [d[0] for d in cur.description]
            recurring = [dict(zip(cols, r)) for r in await cur.fetchall()]
            
            # Calculate monthly recurring cost
            monthly_cost = 0
            for item in recurring:
                freq = item['frequency'].lower()
                if freq == 'monthly':
                    monthly_cost += item['amount']
                elif freq == 'weekly':
                    monthly_cost += item['amount'] * 4.33
                elif freq == 'yearly':
                    monthly_cost += item['amount'] / 12
                elif freq == 'daily':
                    monthly_cost += item['amount'] * 30
            
            return {
                "recurring_expenses": recurring,
                "estimated_monthly_cost": round(monthly_cost, 2),
                "total_count": len(recurring)
            }
    except Exception as e:
        return {"status": "error", "message": f"Error listing recurring: {str(e)}"}


# ==================== SAVINGS GOALS ====================

@mcp.tool()
async def create_savings_goal(goal_name, target_amount, deadline, category="Savings"):
    '''Create a savings goal (e.g., vacation, emergency fund, new phone)'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            cur = await c.execute(
                """INSERT INTO savings_goals
                (goal_name, target_amount, deadline, category)
                VALUES (?,?,?,?)""",
                (goal_name, target_amount, deadline, category)
            )
            goal_id = cur.lastrowid
            await c.commit()
            
            days_left = (datetime.strptime(deadline, "%Y-%m-%d") - datetime.now()).days
            
            return {
                "status": "success",
                "goal_id": goal_id,
                "message": f"✅ Goal created: {goal_name} - ₹{target_amount} by {deadline}",
                "days_remaining": max(0, days_left)
            }
    except Exception as e:
        return {"status": "error", "message": f"Error creating goal: {str(e)}"}


@mcp.tool()
async def update_savings_goal_progress(goal_id, amount_saved):
    '''Update progress on a savings goal'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            await c.execute(
                "UPDATE savings_goals SET current_amount = ? WHERE id = ?",
                (amount_saved, goal_id)
            )
            
            cur = await c.execute(
                "SELECT goal_name, target_amount, current_amount, deadline FROM savings_goals WHERE id = ?",
                (goal_id,)
            )
            goal = await cur.fetchone()
            
            if goal:
                name, target, current, deadline = goal
                percentage = (current / target * 100) if target > 0 else 0
                days_left = (datetime.strptime(deadline, "%Y-%m-%d") - datetime.now()).days
                
                await c.commit()
                return {
                    "status": "success",
                    "goal_name": name,
                    "target": target,
                    "current": current,
                    "remaining": target - current,
                    "progress_percentage": round(percentage, 2),
                    "days_left": max(0, days_left),
                    "message": f"✅ Updated: {percentage:.1f}% complete"
                }
    except Exception as e:
        return {"status": "error", "message": f"Error updating goal: {str(e)}"}


@mcp.tool()
async def get_savings_goals():
    '''View all savings goals and progress'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            cur = await c.execute(
                """
                SELECT id, goal_name, target_amount, current_amount, deadline
                FROM savings_goals
                WHERE deadline >= date('now')
                ORDER BY deadline ASC
                """
            )
            goals = await cur.fetchall()
            
            goal_list = []
            for goal_id, name, target, current, deadline in goals:
                days_left = (datetime.strptime(deadline, "%Y-%m-%d") - datetime.now()).days
                percentage = (current / target * 100) if target > 0 else 0
                
                goal_list.append({
                    "id": goal_id,
                    "name": name,
                    "target": target,
                    "current": current,
                    "remaining": target - current,
                    "progress_percentage": round(percentage, 2),
                    "deadline": deadline,
                    "days_left": max(0, days_left),
                    "status": "✅ On Track" if percentage >= (100 - (days_left / 365 * 100)) else "⚠️ Behind"
                })
            
            return {
                "goals": goal_list,
                "total_goals": len(goal_list),
                "total_target": sum(g['target'] for g in goal_list),
                "total_saved": sum(g['current'] for g in goal_list)
            }
    except Exception as e:
        return {"status": "error", "message": f"Error fetching goals: {str(e)}"}


# ==================== FORECASTING & PREDICTIONS ====================

@mcp.tool()
async def forecast_expenses(months_ahead=1):
    '''Predict next month expenses based on historical data and recurring expenses'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            # Get last 3 months average
            end_date = datetime.now()
            start_date = end_date - timedelta(days=90)
            
            cur = await c.execute(
                """
                SELECT category, SUM(amount) as total
                FROM expenses
                WHERE date BETWEEN ? AND ?
                GROUP BY category
                """,
                (start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d"))
            )
            
            recent_spending = {row[0]: row[1] / 3 for row in await cur.fetchall()}  # Divide by 3 for monthly avg
            
            # Get recurring expenses
            cur = await c.execute("SELECT category, amount, frequency FROM recurring_expenses")
            recurring = await cur.fetchall()
            
            recurring_monthly = defaultdict(float)
            for category, amount, frequency in recurring:
                freq = frequency.lower()
                if freq == 'monthly':
                    recurring_monthly[category] += amount
                elif freq == 'weekly':
                    recurring_monthly[category] += amount * 4.33
                elif freq == 'yearly':
                    recurring_monthly[category] += amount / 12
                elif freq == 'daily':
                    recurring_monthly[category] += amount * 30
            
            # Combine forecasts
            forecast = {}
            all_categories = set(list(recent_spending.keys()) + list(recurring_monthly.keys()))
            
            for category in all_categories:
                base = recent_spending.get(category, 0)
                recurring = recurring_monthly.get(category, 0)
                # Weight: 70% historical, 30% recurring
                forecast[category] = round(base * 0.7 + recurring * 0.3, 2)
            
            total_forecast = sum(forecast.values())
            
            return {
                "forecast_month": (datetime.now() + timedelta(days=30)).strftime("%Y-%m"),
                "category_forecast": sorted(forecast.items(), key=lambda x: x[1], reverse=True),
                "total_predicted": round(total_forecast, 2),
                "recurring_baseline": round(sum(recurring_monthly.values()), 2),
                "based_on_days": 90
            }
    except Exception as e:
        return {"status": "error", "message": f"Error forecasting: {str(e)}"}


# ==================== SMART INSIGHTS ====================

@mcp.tool()
async def get_smart_insights():
    '''Get AI-style insights and recommendations based on your spending patterns'''
    try:
        async with aiosqlite.connect(DB_PATH) as c:
            # Get last 30 days
            end_date = datetime.now()
            start_date = end_date - timedelta(days=30)
            
            cur = await c.execute(
                """
                SELECT category, SUM(amount) as total, COUNT(*) as count
                FROM expenses
                WHERE date BETWEEN ? AND ?
                GROUP BY category
                ORDER BY total DESC
                """,
                (start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d"))
            )
            
            spending = await cur.fetchall()
            
            if not spending:
                return {"insights": [], "message": "Add some expenses first to get insights"}
            
            insights = []
            total_spent = sum(row[1] for row in spending)
            daily_avg = total_spent / 30
            
            # Insight 1: Top spending category
            top_category, top_amount, top_count = spending[0]
            insights.append({
                "type": "TOP_SPENDING",
                "category": top_category,
                "amount": round(top_amount, 2),
                "percentage": round(top_amount / total_spent * 100, 1),
                "message": f"🎯 {top_category} is your biggest expense ({top_amount / top_count:.0f}₹ avg per transaction)"
            })
            
            # Insight 2: Frequency insight
            if len(spending) > 1:
                second_category, second_amount, second_count = spending[1]
                if second_count > top_count:
                    insights.append({
                        "type": "FREQUENCY",
                        "category": second_category,
                        "count": second_count,
                        "message": f"📊 {second_category} has most transactions ({second_count} times), small amounts add up!"
                    })
            
            # Insight 3: Spending pace
            insights.append({
                "type": "DAILY_PACE",
                "daily_average": round(daily_avg, 2),
                "message": f"📈 You're spending ₹{daily_avg:.0f} per day on average"
            })
            
            # Insight 4: Recommendation
            high_spend_categories = [row for row in spending if row[1] / total_spent > 0.20]
            if len(high_spend_categories) > 1:
                insights.append({
                    "type": "OPTIMIZATION",
                    "count": len(high_spend_categories),
                    "message": f"💡 You have {len(high_spend_categories)} categories eating >20% of budget. Consider consolidating!"
                })
            
            return {
                "period": "Last 30 days",
                "total_spent": round(total_spent, 2),
                "insights": insights,
                "recommendation": "🚀 Set monthly budgets for top 3 categories to control spending"
            }
    except Exception as e:
        return {"status": "error", "message": f"Error generating insights: {str(e)}"}


# ==================== EXPORT & REPORTS ====================

@mcp.tool()
async def generate_monthly_report(month=None):
    '''Generate comprehensive monthly expense report'''
    try:
        if not month:
            month = datetime.now().strftime("%Y-%m")
        
        async with aiosqlite.connect(DB_PATH) as c:
            # Month boundaries
            first_day = f"{month}-01"
            last_day_num = 31
            last_day = f"{month}-{last_day_num}"
            
            # Get all expenses
            cur = await c.execute(
                """
                SELECT date, amount, category
                FROM expenses
                WHERE date BETWEEN ? AND ?
                ORDER BY date
                """,
                (first_day, last_day)
            )
            expenses = await cur.fetchall()
            
            # Get budgets for this month
            cur = await c.execute(
                "SELECT category, amount FROM budgets WHERE month = ?",
                (month,)
            )
            budgets = {row[0]: row[1] for row in await cur.fetchall()}
            
            if not expenses:
                return {"status": "no_data", "message": f"No expenses in {month}"}
            
            # Calculate summary
            total = sum(exp[1] for exp in expenses)
            by_category = defaultdict(float)
            for date, amount, category in expenses:
                by_category[category] += amount
            
            # Budget comparison
            budget_comparison = []
            for category, amount in sorted(by_category.items(), key=lambda x: x[1], reverse=True):
                budget = budgets.get(category, 0)
                status = "📉 Under Budget" if amount < budget else "📈 Over Budget" if amount > budget else "✅ On Target"
                budget_comparison.append({
                    "category": category,
                    "spent": round(amount, 2),
                    "budget": round(budget, 2),
                    "variance": round(amount - budget, 2),
                    "status": status
                })
            
            return {
                "month": month,
                "total_spent": round(total, 2),
                "transaction_count": len(expenses),
                "category_breakdown": {cat: round(amt, 2) for cat, amt in by_category.items()},
                "budget_comparison": budget_comparison,
                "days_in_month": len(set(exp[0] for exp in expenses))
            }
    except Exception as e:
        return {"status": "error", "message": f"Error generating report: {str(e)}"}


# ==================== RESOURCES ====================

@mcp.resource("expense:///categories", mime_type="application/json")
def categories():
    try:
        default_categories = {
            "categories": [
                "Food & Dining",
                "Transportation",
                "Shopping",
                "Entertainment",
                "Bills & Utilities",
                "Healthcare",
                "Travel",
                "Education",
                "Business",
                "Subscriptions",
                "Groceries",
                "Personal Care",
                "Other"
            ]
        }
        
        try:
            with open(CATEGORIES_PATH, "r", encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return json.dumps(default_categories, indent=2)
    except Exception as e:
        return json.dumps({"error": f"Could not load categories: {str(e)}"})


# ==================== SERVER START ====================

if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8321)