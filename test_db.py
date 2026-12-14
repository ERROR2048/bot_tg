import asyncio
import aioodbc

# Мы меняем драйвер на базовый {SQL Server} - он есть на всех Windows
# ВМЕСТО DESKTOP-214S97I\\SQLEXPRESS ВСТАВЬТЕ СВОЕ ИМЯ СЕРВЕРА (с двумя слэшами!)
DSN = "Driver={SQL Server};Server=DESKTOP-214S97I\\SQLEXPRESS;Database=MusicBotDB;Trusted_Connection=yes;"

async def test_connection():
    print("⏳ Пробую подключиться к базе...")
    try:
        async with aioodbc.connect(dsn=DSN) as conn:
            print("✅ ПОДКЛЮЧЕНО УСПЕШНО! Ошибок нет.")
            
            async with conn.cursor() as cursor:
                await cursor.execute("SELECT COUNT(*) FROM favorites")
                count = await cursor.fetchone()
                print(f"✅ Таблица 'favorites' найдена. В ней сейчас {count[0]} записей.")
                
    except Exception as e:
        print(f"❌ ОШИБКА ПОДКЛЮЧЕНИЯ:\n{e}")

if __name__ == "__main__":
    asyncio.run(test_connection())