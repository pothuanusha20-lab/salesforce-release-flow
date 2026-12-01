public class ScanDemo {
    public static void updateAll(List<Account> accounts) {
        for (Account a : accounts) {
            Account fresh = [SELECT Id, Name FROM Account WHERE Id = :a.Id];
            fresh.Name = fresh.Name + ' (checked)';
            update fresh;
        }
    }
}
